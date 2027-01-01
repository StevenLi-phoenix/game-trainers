"""编译注入件：python build.py。要 MinGW-w64 的 g++ 在 PATH 里；32 位的两个要 i686 版（没有就跳过）。

游戏开着时它用的 DLL 盖不掉，先关游戏再编译。
"""
import shutil, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOBS = [("llm-desk/native/bg.cpp", "bg5.dll", "-lgdi32 -luser32"), ("llm-desk/native/unity.cpp", "unity3.dll", ""), ("llm-desk/native/il2cpp.cpp", "il2cpp7.dll", ""),
        ("turing-complete/native/place.cpp", "place.dll", ""), ("turing-complete/native/route.cpp", "route3.dll", ""),
        ("turing-complete/native/tcload.cpp", "tcload6.dll", ""), ("mindustry/native/jcall.cpp", "jcall2.dll", "")]
JOBS32 = [("llm-desk/native/sdl32.cpp", "sdl32b.dll", "-ld3d11 -ldxgi -lgdi32 -luser32 -lwinmm"), ("llm-desk/native/inject32.cpp", "inject32.exe", "-municode")]


def build(compiler, jobs):
    for src, out, libs in jobs:
        src = ROOT / src
        if src.exists():
            kind = [] if out.endswith(".exe") else ["-shared"]
            subprocess.run([compiler, *kind, "-O2", "-static", "-o", str(src.with_name(out)), str(src), *libs.split()], check=True)
            print("好了", out)


if __name__ == "__main__":
    build("g++", JOBS)
    if shutil.which("i686-w64-mingw32-g++"):
        build("i686-w64-mingw32-g++", JOBS32)
    else:
        print("没有 i686-w64-mingw32-g++，跳过 32 位的两个")
