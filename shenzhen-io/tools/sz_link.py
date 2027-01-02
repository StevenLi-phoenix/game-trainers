"""深圳 I/O 的进程内接口：和游戏里的小件（native/szhost、szlogic）说话。游戏重开后第一次用会自动装上；不改游戏文件。"""
import ctypes, json, struct, subprocess, time
from ctypes import wintypes
from pathlib import Path

import config

NATIVE = Path(__file__).resolve().parent.parent / "native"
PIPE = r"\\.\pipe\desk-shenzhen"
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class Down(Exception):
    pass


def pid():
    out = subprocess.run(["tasklist", "/fi", "imagename eq Shenzhen.exe", "/fo", "csv", "/nh"], capture_output=True, creationflags=0x08000000).stdout.decode("mbcs", "replace")
    row = next((l.split('","') for l in out.splitlines() if l.lower().startswith('"shenzhen.exe')), None)
    return int(row[1]) if row else None


def _open(wait):
    end = time.time() + wait
    while True:
        try:
            return open(PIPE, "r+b", buffering=0)
        except FileNotFoundError:
            if time.time() > end:
                return None
        except OSError:  # 别人正连着
            if time.time() > end:
                raise Down("接口一直被占着")
        time.sleep(.03)


def install():
    p = pid()
    if not p:
        raise Down("游戏没开着")
    r = subprocess.run([str(config.DESK / "native/inject32.exe"), str(p), str(NATIVE / "clr32.dll")], capture_output=True, creationflags=0x08000000)
    if r.returncode:
        raise Down("接口装不进游戏：" + r.stdout.decode("mbcs", "replace").strip())


def ask(*words):
    """一次请求。返回解析好的内容；游戏那边出错抛 Down。"""
    f = _open(.6)
    if f is None:
        install()
        f = _open(8)
        if f is None:
            raise Down("接口装上了但没有回应")
    with f:
        data = "\x01".join(map(str, words)).encode()
        f.write(struct.pack("<i", len(data)) + data)

        def read(n):
            out = b""
            while len(out) < n:
                got = f.read(n - len(out))
                if not got:
                    raise Down("接口断开了")
                out += got
            return out
        said = read(struct.unpack("<i", read(4))[0]).decode()
    if said.startswith("!"):
        raise Down(said[1:].split("\n")[0].strip())
    return said if words[0] == "!load" else json.loads(said)
