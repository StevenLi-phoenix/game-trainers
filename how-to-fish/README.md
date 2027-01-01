# How to Fish：自动通关 bot 与游戏内桥接插件

一个 BepInEx 插件加一套 Python 脚本，让程序像玩家一样玩 How to Fish（Steam AppID 4001890）：钓鱼、卖鱼、买装备、开船、打 Boss，按路线推进到结局。

它不是改数值的修改器：不改钱、血量、物品、伤害和随机数，也不调用游戏控制台。插件只读取游戏状态，并注入键盘鼠标输入。有三处超出普通玩家的操作，介意的话不要用：

- `teleport`：移动本地玩家。脚本只在同一座岛上走路卡死时用，不跨岛。
- `interact`：不受距离限制地交互，但仍走游戏自己的悬停、交互、拾取流程，钱照扣。
- `aim_track`：插件内逐帧自动瞄准、自动开火，实现方式是鼠标增量和点击。

| 目录 | 内容 |
|---|---|
| [`mod/HowToFishBot/`](mod/HowToFishBot/) | BepInEx 5 插件（C#），在 `127.0.0.1:47800` 提供每行一个 JSON 的 TCP 接口。不是 MCP |
| [`bot/`](bot/) | Python 客户端和各模块：导航、开船、钓鱼、经济、战斗、Boss、整条路线 |
| [`bot/tests/`](bot/tests/) | 离线单元测试，不需要游戏 |
| [`tools/`](tools/) | 安装 / 卸载 BepInEx、部署插件、经 Steam 启动、复制存档、截图、停止脚本 |
| [`data/nav/`](data/nav/) | 第 5 岛火山路线的录制路点（自己走一遍录下的坐标） |
| [`docs/notes.md`](docs/notes.md) | 协议说明、游戏机制发现和踩过的坑 |

适用版本：2026 年 11 月中旬的 Steam 版（Unity 6000.4.4f1，Mono）。没有记下 build 号；之后的版本没有测试过。

## 使用前：关闭联网上传

这个游戏支持最多 8 人的 Steam 合作大厅，还有 Steam 成就。**只在单人存档里用。**

- **联机**：新建存档时把房间类型改成“单人游戏（Singleplayer）”。默认是“仅邀请”，那是 Steam 大厅。单人模式走本机 `127.0.0.1` 的本地服务器，不开 Steam 大厅。已有的联机存档不要拿来用。
  游戏的服务端直接采信客户端上报的伤害，所以联机时自动瞄准会影响别人的进度。插件检测到任何其他玩家或未知连接时，会拒绝全部输入、传送、交互和自瞄命令，并松开所有按键；这条限制没有开关。
- **Steam 云**：Steam 库 → 右键游戏 → 属性 → 通用，关掉云存档。商店页没有标注支持 Steam 云，但存档目录里有 Steam 生成的 `steam_autocloud.vdf`，按启用了处理。
- **成就**：单人模式也会解锁 Steam 成就，游戏里没有找到开关，插件也不拦截。bot 通关过程中解锁的成就会记到你的账号上。能做的是先用 Steam 菜单里的“转至离线”再启动；离线时解锁的成就重新联网后是否会补传，没有核实。
- **排行榜**：游戏代码里没有找到排行榜调用。
- **统计上传**：游戏主程序集里没有找到统计或网页上传代码，引擎和第三方库没有逐一核实。

端口只绑定回环地址，没有鉴权：本机任何程序都能连上来控制游戏，用完请卸载插件或关闭游戏。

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

## 需要自己生成的数据

导航网格和船坞模型是对游戏场景采样得到的，没有收录，运行时会自动生成：

- `data/nav/island<N>_<格距>.npz`：第一次在某座岛上导航时，用射线扫描生成。也可以人在岛上时运行 `python -m bot.nav build`。
- `data/boat/island<N>.npz` 和 `.json`：第一次靠岸或离岸时勘测。也可以运行 `python -m bot.boat2 model --rebuild`。

`tools/dump_weapon_assets.py` 能从你自己的游戏文件里读出武器、弹药、生物的参数，需要另装 UnityPy 和 TypeTreeGeneratorAPI，用 `HTF_GAME_DIR` 指定游戏目录。

## 验证程度

- 原项目的运行记录：在简单难度的单人存档上跑到了结局，其中最后收尾的几步是人工触发的。没有记录证明能从新存档全程无人值守跑完。
- 整理成这份公开版本后没有再进游戏跑过。改动包括：路径改成可配置、`steam_launch.py` 重写了菜单辅助部分、插件去掉了多实例互认。
- 离线测试：`python -m pytest bot/tests`，224 项通过，2 项因为没有真实勘测数据跳过，约 5 分钟。
- 插件：没有用 How to Fish 自己的 DLL 编译。用另一款游戏里更新的 Unity DLL 做过编译检查，除 `Object.GetInstanceID()` 在新版 Unity 里被废弃之外没有错误。
- 普通、困难难度没有测试过。

## 没有收录

- 游戏文件、反编译代码、从反编译代码逐行移植的离线战斗模拟器，以及依赖它的测试。
- 不经过 Steam 直接启动、多开和复制游戏目录的脚本。
- 从场景采样生成的网格、存档、日志、截图、录像。

## 依赖

- [BepInEx](https://github.com/BepInEx/BepInEx) 5.4.23.6（LGPL-2.1），自带 HarmonyX；由安装脚本从官方发布页下载，不随本仓库分发。
- Python：numpy、Pillow、mss、pywin32、pytest。

## 说明

非官方项目，与 Dazed Games 无关。游戏名称和内容归其权利人所有。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码；依赖见上面的“依赖”一节。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
