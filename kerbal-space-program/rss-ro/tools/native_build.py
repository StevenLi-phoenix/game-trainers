"""把算法编译成 kOS 能热加载的 DLL，放进 Ships/Script/native。游戏里下次调用时自动换成新版，不用重启。

python tools/native_build.py tools/ocean/native ocean       # 目录里有 .cs 就按 C# 编译，有 .cpp 就用 MSVC 编译成原生 DLL
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))
OUT = Path(os.environ.get('KSP_NATIVE_DIR', ROOT/'Ships/Script/native'))
TMP = Path(tempfile.gettempdir())/'ksp-native-build'


def csharp(src: Path, name: str, work: Path) -> Path:
    unique = f'{name}_{time.strftime("%Y%m%d%H%M%S")}'       # 程序集名每次不同，Mono 才会当成新的加载
    files = ''.join(f'<Compile Include="{f}" />' for f in sorted(src.glob('*.cs')))
    (work/'algo.csproj').write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net48</TargetFramework><LangVersion>9</LangVersion>'
        f'<AssemblyName>{unique}</AssemblyName><EnableDefaultCompileItems>false</EnableDefaultCompileItems><DebugType>none</DebugType>'
        '<Optimize>true</Optimize><OutputPath>out\\</OutputPath><AppendTargetFrameworkToOutputPath>false</AppendTargetFrameworkToOutputPath></PropertyGroup>'
        f'<ItemGroup>{files}<PackageReference Include="Microsoft.NETFramework.ReferenceAssemblies" Version="1.0.3" PrivateAssets="all" /></ItemGroup></Project>', 'utf8')
    r = subprocess.run(['dotnet', 'build', '-c', 'Release', '-nologo', '-v', 'q', str(work/'algo.csproj')], capture_output=True, text=True, encoding='utf8', errors='replace')
    if r.returncode:
        sys.exit('\n'.join(sorted({x for x in r.stdout.splitlines() if 'error' in x})) or r.stdout+r.stderr)
    return work/'out'/f'{unique}.dll'


def cpp(src: Path, name: str, work: Path) -> Path:
    where = r'C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe'
    vs = subprocess.run([where, '-latest', '-products', '*', '-property', 'installationPath'], capture_output=True, text=True).stdout.strip()
    files = ' '.join(f'"{f}"' for f in sorted(src.glob('*.cpp')))
    bat = work/'build.bat'
    bat.write_text(f'@call "{vs}\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul\n@cd /d "{work}"\n'
                   f'@cl /nologo /utf-8 /std:c++20 /O2 /EHsc /LD {files} /Fe:{name}.dll\n', 'mbcs')
    r = subprocess.run(['cmd', '/c', str(bat)], capture_output=True, text=True, errors='replace')
    if r.returncode:
        sys.exit(r.stdout+r.stderr)
    return work/f'{name}.dll'


def main() -> None:
    src, name = Path(sys.argv[1]).resolve(), sys.argv[2]
    work = TMP/name
    work.mkdir(parents=True, exist_ok=True)
    dll = (cpp if list(src.glob('*.cpp')) else csharp)(src, name, work)
    OUT.mkdir(parents=True, exist_ok=True)
    part = OUT/f'{name}.part'
    part.write_bytes(dll.read_bytes())
    os.replace(part, OUT/f'{name}.dll')                      # 一次替换，游戏不会读到半个文件
    print('已放入', OUT/f'{name}.dll', dll.stat().st_size, '字节')


if __name__ == '__main__':
    main()
