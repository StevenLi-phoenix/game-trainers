# 编程农场：大模型自动游玩

让大模型自己玩《编程农场》（The Farmer Was Replaced）：写游戏里的脚本、解锁科技、拿成就。它通过游戏内插件运行代码、读资源和报错，不用看图找坐标。

| 命令 | 作用 |
|---|---|
| `state` / `tree` / `ach` | 资源和可解锁项 / 整棵科技树 / 还没拿到的成就 |
| `run 文件` / `stop` | 运行或停止工作目录里的脚本，连同它 `import` 的文件 |
| `unlock 名字` | 花资源解锁或升级 |
| `wait 秒 …` | 等待，资源攒够、脚本停了或报错就提前返回 |
| `sim 文件 …` | 用离线模拟器比较几份脚本的产量，不动真游戏 |

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境，设好模型接口。
2. 编译插件（需要 .NET SDK）：

   ```powershell
   cd the-farmer-was-replaced
   $game = "C:\Program Files (x86)\Steam\steamapps\common\The Farmer Was Replaced"
   dotnet build -c Release mod "-p:GameDir=$game"
   dotnet build -c Release logic "-p:GameDir=$game"
   ```

3. 可选：编译 [TFWR-SIMULATOR](https://github.com/ProtonDev-sys/TFWR-SIMULATOR)，把 `tfwr-sim.exe` 的路径设进环境变量 `TFWR_SIM`，才能用 `sim`。

## 使用

在 `the-farmer-was-replaced` 目录运行，Python 用 llm-desk 的那一份：

```powershell
$py = "..\llm-desk\.venv\Scripts\python.exe"
& $py tools\instance.py start        # 备份存档、装插件、从 Steam 开游戏
& $py ..\llm-desk\tools\master.py    # 让模型开始打，带字幕和录像
& $py tools\instance.py stop         # 关游戏
& $py tools\instance.py uninstall    # 还原游戏安装目录
```

## 限制

- 适用 Steam build 26732695，中文界面。
- 109 个成就里最后十几个要大量刷资源，另用了专门的刷量脚本，没有收录。
- 两个排行榜成就不做，`leaderboard_run` 会被拒绝。
- 模型只用名为 `DeepSeek` 的存档位，没有就新建；第一次启动时把全部存档备份到 `llm-desk\run\farmer\save-backup`。退出后游戏会切回你原来的存档位。
- 离线模拟器只支持地面玩法，不支持采矿 DLC。
- 会解锁 Steam 成就。
- 整理成这一版后只编译和载入过，没有再进游戏跑。

[经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。离线模拟器要另外下载，它用 MIT 许可。
