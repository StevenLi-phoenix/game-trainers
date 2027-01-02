"""编译深圳 I/O 用的注入件：python native/build.py。要 Visual Studio 2022 的 C++ 生成工具（含 x86），C# 用系统自带的编译器。

游戏开着时它用的 DLL 盖不掉，先关游戏再编译。
"""
import os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DESK = HERE.parents[1] / "llm-desk/native"
CSC = r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"
VSWHERE = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"


def main():
    for n in ("szhost", "szlogic"):
        subprocess.run([CSC, "/nologo", "/target:library", "/platform:x86", "/utf8output", "/codepage:65001", "/optimize", f"/out:{HERE / n}.dll", str(HERE / f"{n}.cs")], check=True)
        print("好了", n + ".dll")
    found = subprocess.run([str(VSWHERE), "-products", "*", "-latest", "-property", "installationPath"], capture_output=True, text=True).stdout.strip() if VSWHERE.exists() else ""
    vars32 = Path(found) / "VC/Auxiliary/Build/vcvars32.bat"
    if not found or not vars32.exists():
        sys.exit("没找到 Visual Studio 的 C++ 生成工具")
    bat = HERE / "build.bat"
    cl = "cl /nologo /utf-8 /O2 /MT /EHsc"
    bat.write_text(f'@echo off\ncall "{vars32}" >nul\ncd /d "{HERE}"\n{cl} /LD clr32.cpp /Fe:clr32.dll || exit /b 1\n'
                   f'{cl} /LD "{DESK}\\sdl32.cpp" /Fe:"{DESK}\\sdl32b.dll" || exit /b 1\n{cl} "{DESK}\\inject32.cpp" /Fe:"{DESK}\\inject32.exe" || exit /b 1\n', "mbcs")
    try:
        subprocess.run(["cmd", "/c", str(bat)], check=True)
    finally:
        bat.unlink()
        for d in (HERE, DESK):
            for f in [*d.glob("*.obj"), *d.glob("*.exp"), *d.glob("*.lib")]:
                f.unlink()
    print("好了 clr32.dll、sdl32b.dll、inject32.exe")


main()
