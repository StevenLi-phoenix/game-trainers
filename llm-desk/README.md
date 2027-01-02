# llm-desk：让大模型玩 Steam 游戏

这个仓库里几个“模型自己打”的游戏共用的部分：代理循环、后台截图和点击、字幕、录像、看守。现在有这几个游戏在用：

| 游戏 | 代号 |
|---|---|
| [图灵完备](../turing-complete/) | `turing` |
| [Mindustry](../mindustry/) | `mindustry` |
| [苏丹的游戏](../sultans-game/) | `sultan` |
| [暗黑地牢](../darkest-dungeon/) | `darkest` |
| [梦幻魔法公主](../magical-princess/) | `princess`，用自己的启动脚本 |
| [深圳 I/O](../shenzhen-io/) | `shenzhen` |
| [编程农场](../the-farmer-was-replaced/) | `farmer`，用自己的启动脚本 |
| [犹格索托斯的庭院](../yog-sothoths-yard/) | 自带启动脚本 |
| [破门而入 2](../door-kickers-2/) | `dk2`，用自己的启动脚本 |

- 游戏窗口不用在前台，不占用你的鼠标和键盘。
- 游戏静音、锁 30 帧。截图时窗口闪蓝框，读界面时亮绿框。
- 左下角字幕显示模型正在做什么，游戏上画出它的虚拟光标。
- 可选录像：画面、字幕和游戏声音，每小时一段。

## 安装

需要 Windows、Python 3.12 以上、[MSYS2](https://www.msys2.org/) 的 MinGW-w64 `g++`（在 PATH 里），以及一个兼容 OpenAI 接口、支持图片输入和工具调用的模型。

```powershell
cd llm-desk
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python native\build.py        # 编译要注入游戏的 DLL
```

录像另需 [ffmpeg](https://ffmpeg.org/) 和 .NET 8 SDK：

```powershell
dotnet build -c Release record\loopcap
dotnet build -c Release record\route
```

设置模型接口：

```powershell
$env:LLM_API_KEY = "你的 key"
$env:LLM_API_URL = "https://…/v1/chat/completions"
$env:LLM_MODEL   = "模型名"
```

## 使用

先启动 Steam，再开游戏和主控：

```powershell
.venv\Scripts\python tools\desk.py start turing   # 开游戏、静音、摆好窗口
.venv\Scripts\python tools\master.py              # 接管所有开着的游戏
```

- 停下：关掉游戏，或按 Ctrl+C 停主控。
- 中途给模型留言：把话写进 `run\<代号>\work\inbox.txt`。
- 单独重启一件：`tools\master.py restart <代号> <driver|overlay|cursor|record>`。
- 对话记录、模型的笔记和日志都在 `run\`。

本机的开关写在 `run\games\<代号>.json`，会盖过游戏目录里的 `game.json`，改完立即生效：

```json
{"play": true, "record": false, "place": [0, 0, 1174, 688]}
```

| 环境变量 | 作用 | 默认 |
|---|---|---|
| `LLM_DESK_HOME` | 运行目录 | `llm-desk\run` |
| `LLM_DESK_PLACE` | 游戏窗口位置：x,y,宽,高 | `0,0,1174,688` |
| `LLM_DESK_VIDEOS` | 录像目录 | `run\videos` |
| `LLM_DESK_AUDIO_DEVICE` | 录声音用的虚拟声卡 GUID，不设就没有声音 | 空 |

## 限制

- 只用于离线单机。它会向游戏进程注入 DLL，不要用在有反作弊或联机的游戏上。
- 会解锁 Steam 成就。开打前先备份存档，按需关掉 Steam 云存档。
- 模型写的 Python 会在本机直接运行，没有沙盒。
- 调用模型会产生费用，没有内置上限。
- 这里是整理后的版本：编译、载入和命令解析都测过，没有再连游戏完整跑一局。

[加一个游戏](docs/development.md) · [经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
