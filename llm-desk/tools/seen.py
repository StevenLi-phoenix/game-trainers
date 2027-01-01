"""光标窗和闪框窗把“此刻屏幕上画的是什么”写进共享内存，录像照着叠进画面，两边永远一致。"""
import mmap, struct, time

KEYS = (None, "left", "right", "middle")
CURSOR, FRAME = struct.Struct("<dhhBBBb"), struct.Struct("<dB")
_books = {}


def _book(name):
    if name not in _books:
        _books[name] = mmap.mmap(-1, 32, tagname=f"Local\\{name}")
    return _books[name]


def put_cursor(game, x, y, key):
    """key 与 cursor_art.frame 的参数相同：(按着哪个键, (波纹是哪个键, 0 到 9) 或 None, 滚轮方向)。"""
    held, wave, spin = key
    CURSOR.pack_into(_book(f"desk-cursor-{game}"), 0, time.time(), round(x), round(y), KEYS.index(held),
                     KEYS.index(wave[0]) if wave else 0, wave[1] if wave else 0, spin)


def cursor(game):
    t, x, y, held, w, n, spin = CURSOR.unpack_from(_book(f"desk-cursor-{game}"), 0)
    return (x, y, (KEYS[held], (KEYS[w], n) if w else None, spin)) if time.time() - t < 2 else None


def put_frame(game, kind, deep):
    FRAME.pack_into(_book(f"desk-edge-{game}{kind}"), 0, time.time(), deep)


def frame(game):
    """此刻亮着的边框 {种类: 深浅 0 到 255}：空字符串是蓝框，~read 是绿框。"""
    now = {k: FRAME.unpack_from(_book(f"desk-edge-{game}{k}"), 0) for k in ("~read", "")}
    return {k: deep for k, (t, deep) in now.items() if deep and time.time() - t < 0.5}
