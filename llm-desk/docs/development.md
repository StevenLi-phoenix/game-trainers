# 开发文档

## 结构

| 路径 | 内容 |
|---|---|
| `agent/agent.py` | 代理循环：调用模型、执行工具、压缩上下文 |
| `agent/mcp_agent.py` | 玩自带 MCP 的游戏：工具原样给模型，不截图、不碰鼠标。用法和环境变量写在文件开头 |
| `agent/ptc.py` | 模型写的 Python 在这里跑，是常驻会话 |
| `tools/master.py` | 主控：按登记拉起、看守、停止各件 |
| `tools/driver.py` | 一个游戏的驱动：准备工作目录，反复拉起代理 |
| `tools/game.py` | 给模型用的操控命令：截图、点击、拖动、按键、等待 |
| `tools/desk.py` | 开游戏、找窗口、截图、发输入、摆窗口、静音 |
| `tools/overlay.py`、`cursor.py`、`snap.py` | 字幕、虚拟光标、截图和读界面的边框 |
| `tools/record.py`、`record/` | 录像和单独录一个程序的声音 |
| `tools/revive.py` | 画面长时间不动时，备份存档后重开 |
| `tools/il2cpp.py`、`native/il2cpp.cpp` | 在 Unity IL2CPP 游戏里按名字调用函数、读对象 |
| `native/` | 注入件：锁帧、后台点击、假装有焦点；`sdl32`、`inject32` 给 32 位游戏用 |

## 加一个游戏

在仓库根目录建 `<game-name>/`，放进下面几样，主控会自己发现：

- `game.json`：登记。
- `prompt.md`：给模型的开场说明。
- `tools/cmd_<代号>.py`（可选）：专用命令。提供 `COMMANDS` 和 `run(cmd, rest, do, grab, flash, pointer)`，`INLINE` 列出可以在常驻会话里直接跑的。

| 字段 | 意思 |
|---|---|
| `id` | 代号 |
| `name`、`exe`、`appid` | 游戏名、进程名、Steam 编号，必填 |
| `say_port` | 字幕用的本机端口，每个游戏不同 |
| `play`、`record` | 让模型打、录像 |
| `hook`、`unity`、`sdl32` | 装哪种锁帧注入件：自研引擎、Unity、32 位 SDL |
| `args` | Steam 启动参数 |
| `saves` | 存档目录，重开前先备份 |
| `place` | 窗口位置和大小 |
| `gpu` | 游戏在哪块显卡上（d3d11va 序号），录像在同一块上抓 |
| `cursor` | `false` 不画虚拟光标 |
| `driver` | 自己的驱动脚本 |
| `revive` | `false` 卡死也不自动重开（游戏得用自己的启动方式开时用） |
| `dpi_scaled` | 窗口被系统按缩放比例缩小时设 `true` |
