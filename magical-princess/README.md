# 梦幻魔法公主：大模型自动游玩

让大模型自己玩《梦幻魔法公主》（Magical Princess），一个周目接一个周目地拿成就。它通过游戏内插件读界面文字、按按钮，不用看图找坐标。

| 命令 | 作用 |
|---|---|
| `ui` | 列出能点的按钮（带编号）和屏上全部文字 |
| `click 编号` / `tap 文字 …` | 按编号点，或按文字连点几步；等界面站稳再返回 |
| `skip` | 连翻剧情和过场，遇到选项或能操作的画面就停，汇总途中的增减 |
| `at`、`rat`、`drag`、`key` | 点坐标、右键、拖动、按键 |

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境，设好模型接口。
2. 编译插件（需要 .NET SDK）：

   ```powershell
   cd magical-princess
   $game = "C:\Program Files (x86)\Steam\steamapps\common\Magical Princess"
   dotnet build -c Release mod "-p:GameDir=$game"
   dotnet build -c Release logic "-p:GameDir=$game"
   ```

## 使用

在 `magical-princess` 目录运行，Python 用 llm-desk 的那一份：

```powershell
$py = "..\llm-desk\.venv\Scripts\python.exe"
& $py tools\princess.py start        # 备份存档、装插件、从 Steam 开游戏
& $py ..\llm-desk\tools\master.py    # 让模型开始打，带字幕和录像
& $py tools\princess.py stop         # 关游戏
& $py tools\princess.py uninstall    # 还原游戏安装目录
```

## 限制

- 适用 Steam build 27493974，中文界面。
- 没有全成就：15 个周目拿到 51/100。
- 一个月的日程要一两分钟，大部分时间花在等界面稳定。
- 第一次启动时会把存档整份备份到 `llm-desk\run\princess\save-backup`。已有的手动存档被改动时会自动写回，模型只能用空的档位；先留出第 5–8 档。
- 自动存档会被模型的进度覆盖。
- 会解锁 Steam 成就。
- 整理成这一版后只编译和载入过，没有再进游戏跑。

[经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
