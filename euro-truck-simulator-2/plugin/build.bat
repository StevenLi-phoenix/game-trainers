@echo off
rem Builds plugin\build\ets2auto.dll with MSVC (x64). Usage: build.bat [install]
rem Set VCVARS to your vcvars64.bat and ETS2_GAME_DIR to the game folder when the defaults do not match.
setlocal
if not defined VCVARS set VCVARS=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat
if not exist "%VCVARS%" set VCVARS=C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat
call "%VCVARS%" >nul || exit /b 1
cd /d %~dp0
if not exist build mkdir build
cl /nologo /utf-8 /O2 /MT /EHsc /std:c++17 /W3 /LD /Isdk\include /Isrc src\bridge.cpp /Fo:build\ /Fe:build\ets2auto.dll /link /DEF:src\ets2auto.def user32.lib || exit /b 1
if not defined ETS2_GAME_DIR set ETS2_GAME_DIR=C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2
if /I not "%1"=="install" exit /b 0
if not exist "%ETS2_GAME_DIR%\bin\win_x64\plugins" mkdir "%ETS2_GAME_DIR%\bin\win_x64\plugins"
copy /Y build\ets2auto.dll "%ETS2_GAME_DIR%\bin\win_x64\plugins\ets2auto.dll"
