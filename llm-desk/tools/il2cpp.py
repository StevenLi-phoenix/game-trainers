"""往 native/il2cpp<n>.dll（装在 Unity 游戏里的反射口）发命令。没装就先装上；游戏退出即失效。

ask([("classes", "Card"), ("call", "UnityEngine.Time", "get_frameCount")]) → 每条命令一个结果；出错的那条是 Err。
命令见 native/il2cpp.cpp 里 run() 上面的说明。对象是 {"h": 编号, "c": 类名}，当参数或目标时写 #编号（ref(x)）。
"""
import ctypes, json, mmap, struct, tempfile, time
from contextlib import contextmanager
from pathlib import Path

NATIVE = Path(__file__).resolve().parent.parent / "native"
LOG = Path(tempfile.gettempdir()) / "desk-il2cpp.log"
REQ, REP = 1 << 19, 1 << 22
SIZE = 16 + REQ + REP
_maps = {}
_k = ctypes.WinDLL("kernel32")
_k.CreateMutexW.restype = ctypes.c_void_p
for _f in (_k.WaitForSingleObject, _k.ReleaseMutex, _k.CloseHandle):
    _f.argtypes = [ctypes.c_void_p] + ([ctypes.c_uint] if _f is _k.WaitForSingleObject else [])


@contextmanager
def lock(pid, wait=150.0):
    """同一时间只让一个进程用反射口：请求区只有一份，"drop" 还会放掉别人手里的对象。同一线程可重入。"""
    h = _k.CreateMutexW(None, False, f"Local\\desk-il2cpp-{pid}")
    try:
        if _k.WaitForSingleObject(h, int(wait * 1000)) not in (0, 0x80):
            raise RuntimeError("别的进程一直占着反射口")
        try:
            yield
        finally:
            _k.ReleaseMutex(h)
    finally:
        _k.CloseHandle(h)


class Err(str):
    def __bool__(self):
        return False


def ref(x):
    return f"#{x['h']}"


def build():
    """编号最大的那个 il2cpp<n>.dll。"""
    return max((p for p in NATIVE.glob("il2cpp*.dll")), key=lambda p: int(p.stem[6:] or 0))


def connect(pid):
    dll = build()
    if (pid, dll.stem) not in _maps:
        _maps[pid, dll.stem] = mmap.mmap(-1, SIZE, tagname=f"Local\\desk-{dll.stem}-{pid}")
    m = _maps[pid, dll.stem]
    if struct.unpack_from("<I", m, 0)[0] != 1:
        import inject
        inject.inject(pid, dll)
        end = time.time() + 5
        while struct.unpack_from("<I", m, 0)[0] != 1:
            if time.time() > end:
                raise RuntimeError(f"反射口装上了但没就绪，看 {LOG}")
            time.sleep(0.05)
    return m


def note(text):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} pid {text}\n")


def ask(pid, commands, wait=8.0):
    """超时和超过 2 秒的请求记进日志，好分清是游戏自己卡还是哪条命令慢。"""
    start, what = time.time(), ",".join(" ".join(str(v) for v in c[:3])[:60] for c in commands[:4])
    try:
        with lock(pid):
            return _ask(pid, commands, wait)
    except RuntimeError as e:
        note(f"{pid} {e}（{len(commands)} 条：{what}）")
        raise
    finally:
        if time.time() - start > 2:
            note(f"{pid} 慢 {time.time() - start:.1f} 秒（{len(commands)} 条：{what}）")


def _ask(pid, commands, wait):
    m = connect(pid)
    req = "\n".join("\t".join(str(v).replace("\t", " ").replace("\n", " ") for v in c) for c in commands).encode("utf-8")
    if len(req) >= REQ:
        raise ValueError("请求太长")
    seq, done = struct.unpack_from("<II", m, 4)
    end = time.time() + wait
    while seq != done:  # 上一批还没跑完
        if time.time() > end:
            raise RuntimeError("游戏没有回应（上一批命令还挂着，游戏可能卡住了）")
        time.sleep(0.01)
        seq, done = struct.unpack_from("<II", m, 4)
    m[16:16 + len(req)] = req
    struct.pack_into("<I", m, 12, len(req))
    seq = (seq + 1) & 0x7FFFFFFF
    struct.pack_into("<I", m, 4, seq)
    while struct.unpack_from("<I", m, 8)[0] != seq:
        if time.time() > end:
            raise RuntimeError("游戏没有回应")
        time.sleep(0.005)
    at = 16 + REQ
    raw = m[at:m.find(b"\0", at)].decode("utf-8", "replace")
    out = [json.loads(line) for line in raw.split("\n") if line]
    return [Err(v["err"]) if isinstance(v, dict) and "err" in v else v for v in out]
