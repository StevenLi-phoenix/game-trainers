# How to Fish：自动通关

一个 BepInEx 插件加一套 Python 脚本，像玩家一样钓鱼、卖鱼、买装备、开船、打 Boss，按路线推进到结局。插件只读取游戏状态并注入键鼠输入，不改钱、血量、物品和随机数。

有三处超出普通玩家的操作：

- `teleport`：在同一座岛上走路卡死时移动玩家，不跨岛。
- `interact`：不受距离限制地交互，钱照扣。
- `aim_track`：逐帧自动瞄准和开火。

| 目录 | 内容 |
|---|---|
| [`mod/HowToFishBot/`](mod/HowToFishBot/) | BepInEx 5 插件，在 `127.0.0.1:47800` 提供 JSON 接口 |
| [`bot/`](bot/) | Python 客户端、导航、开船、钓鱼、经济、战斗、整条路线 |
| [`tools/`](tools/) | 安装、卸载、启动、复制存档、截图、停止 |

## 安装

需要 Windows、Python（开发和测试用的是 3.12）、.NET SDK 和正版游戏。以下命令在本目录的 PowerShell 里运行。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 从官方 GitHub Release 下载 BepInEx 5.4.23.6，核对 SHA-256 后装进游戏目录
powershell -ExecutionPolicy Bypass -File tools\install_bepinex.ps1

# 用你本机的游戏 DLL 编译插件并复制到 BepInEx\plugins
powershell -ExecutionPolicy Bypass -File tools\deploy_mod.ps1
```

游戏目录默认是 `C:\Program Files (x86)\Steam\steamapps\common\How to Fish`，装在别处时两个脚本都加 `-GameDir "<路径>"`。有的安装在里面还多一层 `How to Fish` 文件夹，脚本会自己找。

卸载：`tools\uninstall_bepinex.ps1`。它按安装清单删除，加 `-Purge` 连 BepInEx 运行时生成的文件一起删。

## 使用

先备份存档目录 `%USERPROFILE%\AppData\LocalLow\Dazed Games\How to Fish\Saves`。

```powershell
$py = ".venv\Scripts\python.exe"

# 经 Steam 启动，新建一个单人、简单难度的存档（已存在就读取）
& $py tools\steam_launch.py --save MySave --create

# 只看计划，不发任何输入
& $py -m bot.run --dry-run

# 从当前进度一直跑到结局；也可以只跑一个阶段
& $py -m bot.run -v
& $py -m bot.run --stage swamp

# 单独钓鱼 10 轮；单独打一个 Boss
& $py -m bot.run_fishing -n 10
& $py -m bot.run_boss spider_crab

# 停止主循环并松开所有按键
& $py tools\stop_run.py
```

- 进度每次都从游戏状态重新推算，中断后重新运行 `bot.run` 会接着做。
- 先用 `tools\clone_save.py <原存档> <新存档>` 复制一份存档再试。它只改存档名，写入前会备份整个存档目录。
- 截图、控制文件和实例登记默认放在 `%LOCALAPPDATA%\HowToFishBot`。要换位置就设用户环境变量 `HTF_WORK_DIR`，插件和脚本都读它，设好后重启 Steam。
- 端口可以改：游戏侧用启动参数 `-botport` 或环境变量 `HTF_BOT_PORT`，脚本侧用 `--port` 或 `HTF_PORT`。`steam_launch.py` 和 `stop_run.py` 固定用 47800。

自己写脚本：

```python
from bot.client import GameClient

g = GameClient()
s = g.state()
print(s["player"]["pos"], s["save"]["Name"])
g.look_at(yaw=90, pitch=0)
g.release_all()
```

## 限制

- **只在单人存档里用**。新建存档时把房间类型改成“单人游戏（Singleplayer）”，默认的“仅邀请”是 Steam 大厅。检测到其他玩家时插件会拒绝全部输入。
- 先关掉 Steam 云存档。单人模式也会解锁成就。
- 适用 2026 年 11 月中旬的 Steam 版，之后的版本没有测试。只在简单难度下跑到过结局，最后几步由人工触发。
- 端口没有鉴权，本机任何程序都能连上来，用完请卸载插件或关闭游戏。

[开发文档](docs/development.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- [BepInEx](https://github.com/BepInEx/BepInEx) 5.4.23.6（LGPL-2.1），由安装脚本从官方发布页下载。

与 Dazed Games 无关。
