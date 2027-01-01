# 欧洲卡车模拟 2：自动驾驶与任务自动化

一个 Python 程序加一个 SCS SDK 插件：读取遥测和地图，规划路线，自己踩油门、刹车、打方向，并用 OCR 操作接单、休息、卸货界面。
附带一个不需要游戏的离线模拟器。不是 MCP 服务，也不使用大模型。

**现状：研究代码，不能无人值守。** 新的驾驶栈还没有在游戏里完整开过一趟，默认不驾驶。旧的驾驶栈在游戏里跑过，
运行记录中只有 1 次完整交货，碰撞和卡住很常见。

## 使用前：关闭联网上传

只在离线单机、专门新建的档案里用。

| 要关的 | 在哪里 | 核实情况 |
|---|---|---|
| World of Trucks（外部合同、线上成绩和统计） | 退到档案选择界面，选中档案 → 编辑（Edit）→ 删掉 World of Trucks 的用户名/邮箱 → 应用（Apply）。新建档案时不要登录 | 来自 [SCS 官方论坛的玩家帖](https://forum.scssoft.com/viewtopic.php?t=140313)和 Steam 社区，没有找到官方说明页，也没有在游戏里试过 |
| Steam 云存档（按档案） | 档案选择 → 编辑 → 取消勾选 Use Steam Cloud（公司名下方） | 来自 [Steam 社区讨论](https://steamcommunity.com/app/227300/discussions/0/2566437997125410982)，帖子讲的是勾选方法，未勾选的档案只存在本地 |
| Steam 云存档（整个游戏） | Steam 库 → 右键游戏 → 属性 → 通用 → 关闭云存档 | Steam 通用设置 |
| 成就 | 没有核实到游戏内开关。用 Steam 菜单 → 转至离线，或接受成就会解锁 | 离线期间解锁的成就，重新联网后可能同步 |
| Convoy、TruckersMP | 不要进入 | 见下 |

不要在 TruckersMP、Convoy 或 World of Trucks 外部合同 / 活动中使用：会影响别人，也可能被封号。程序**不会**检测自己是否处于联机，
也没有任何隐藏自身的功能，要靠你自己确认。先备份档案目录（“文档\Euro Truck Simulator 2”）。

`run` 会在游戏里接单、花钱、睡觉、叫拖车，这些都会写进存档。

## 目录

| 路径 | 内容 |
|---|---|
| `ets2bot/` | 主程序：地图、路线、车道规划、搜索、任务状态机、界面操作 |
| `ets2bot/mission/` | 任务状态机和技能 |
| `ets2bot/sim/` | 离线模拟器，场景 S1–S13 |
| `plugin/` | 自有插件 `ets2auto.dll` 的源码、SDK 头文件、构建脚本 |
| `scripts/` | 快照、辨识（`ident/`）、测量和小工具 |
| `tests/` | 测试；缺数据的自动跳过 |
| `docs/architecture.md` | 结构和代码注释里的编号 |
| `docs/notes.md` | 经验、辨识结果、踩过的坑 |
| `docs/MAPDATA.md` | 从自己的游戏生成地图数据 |
| `docs/ETS2LA_PLUGIN.md` | 第三方插件的构建和内存布局 |
| `THIRD_PARTY.md` | 第三方来源和许可证 |

## 环境

- Windows，游戏 1.62.*（实际用的是 1.62.3.3）。ETS2LA 插件会检查版本，游戏更新后要换插件并重新导出地图。
- 界面操作只适配**简体中文、2560×1440**。
- 变速箱用自动（arcade）模式。
- Python 3.12 或更新；编译插件需要 MSVC。

## 安装

```bat
python -m venv .venv
.venv\Scripts\pip install -e .[dev]
```

程序都在本目录下以 `python -m ets2bot...` 运行。

**1. 自有插件**

- `plugin\build.bat`：只编译，输出 `plugin\build\ets2auto.dll`；
- `plugin\build.bat install`：编译并复制到游戏的 `bin\win_x64\plugins`。

编译器路径不对时设环境变量 `VCVARS` 指向 `vcvars64.bat`。游戏不在标准 Steam 路径时设 `ETS2_GAME_DIR`。
游戏启动时会提示加载了高级 SDK 功能，选确定。

**2. ETS2LA 插件**：按 [docs/ETS2LA_PLUGIN.md](docs/ETS2LA_PLUGIN.md) 从上游构建。只用插件，不要运行 ETS2LA 桌面程序。

**3. 地图数据**：按 [docs/MAPDATA.md](docs/MAPDATA.md) 生成 `data/map/`。

环境变量：

| 变量 | 作用 | 默认 |
|---|---|---|
| `ETS2_GAME_DIR` | 游戏目录 | `C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2` |
| `ETS2_HOME_DIR` | 游戏的用户目录 | “文档”下的 `Euro Truck Simulator 2` |
| `ETS2BOT_TMP` | 模拟报告、截图等临时输出 | 本目录的 `tmp/` |

## 使用

**只读检查**（不发送输入）

| 命令 | 作用 |
|---|---|
| `python -m ets2bot.shm` | 打印遥测，加 `-v` 更详细 |
| `python -m ets2bot.ets2la_mem` | 周围车辆、灯、导航路线 |
| `python -m ets2bot.navigate plan` | 规划到当前任务终点，输出 `data/route.png` |

**任务循环**

| 命令 | 作用 |
|---|---|
| `python -m ets2bot.run --max-hours 1` | 默认不驾驶：操作界面、规划，到需要开车时停下 |
| `python -m ets2bot.run --preflight` | 静止时测各按键的延迟，会按灯光、手刹、发动机等键 |
| `python -m ets2bot.run --drive` | 允许新栈驾驶，没有在游戏里验证过 |

停止：按一次 Ctrl+C，或新建文件 `data/STOP`。程序会先把车停稳再退出。
缺辨识模型、地图、车身尺寸或任一插件时拒绝启动，原因在 `data/run.log`，退出码 2。

**旧栈驾驶**没有命令行入口，要从 Python 调用。会真的接单、开车，要有人看着：

```python
from ets2bot import navigate, run
from ets2bot.shm import Bridge
from ets2bot.vehicle import Vehicle

br = Bridge()
try:
    print(run.cycle(navigate.mapdata(), br, Vehicle(br)))   # 一轮：接单 / 休息 / 送货
finally:
    br.stop()
```

**模拟器**（需要地图、辨识结果和两个快照）

```bat
python -m ets2bot.sim list
python -m ets2bot.sim run S1
python -m ets2bot.sim run S3 --set gap=30.0 lead_decel=6.0
python -m ets2bot.sim validate --windows 10,30,60
```

S1–S5、S7、S12、S13 的地点来自地图；S6、S8–S11 的地点围绕原来那份快照（布鲁塞尔附近的一趟任务），换成自己的快照后可能报错或换了地点。

命令行只能选旧栈（`--driver old`）或不操作（`idle`）。新栈在模拟器里用 `python tests/p6/regress.py S1`。

## 生成数据

`data/` 全部不随源码分发。按顺序生成：

| 数据 | 怎样得到 |
|---|---|
| `data/map/` | `docs/MAPDATA.md` |
| `data/sim/*_snapshot.json` | 挂好车、停在有车流的路上，暂停游戏，运行 `python scripts/snapshot_sim.py`。脚本是整理时新写的，没有在游戏里跑过 |
| `data/logs/*.csv`、`data/run.log` | 旧栈行驶时自动记录；辨识脚本读这种格式 |
| `data/ident/rig_snapshot.json` | 游戏运行时 `python scripts/ident/snapshot_rig.py` |
| `data/ident/*.json` | 依次运行 `scripts/ident/` 的 `fit_steering`、`fit_kinematic`、`fit_longitudinal`、`fit_standstill`、`fit_fuel`、`fit_travel_time`、`fit_frame` |
| `data/ident/e_int.json`、`e_v.json`、`screen_idle.json` | `scripts/measure_e_int.py`、`measure_e_v.py`、`screen_idle_luma.py` |
| `data/ident/rig_dims.json` | 手工填写，格式见 `docs/notes.md` |

缺数据时能用的部分：

| 缺什么 | 还能用 |
|---|---|
| 全部缺 | 插件、`shm`、`ets2la_mem`、OCR 和键鼠工具、状态机、事件日志，以及不依赖数据的测试 |
| 有地图，没有辨识 | 加上 `navigate plan`、车道图、路线规划；模拟器要加 `--provisional`，结果无效 |
| 没有 ETS2LA 插件 | 遥测和规划可用；驾驶拒绝启动 |

## 验证情况

运行 `python -m pytest -p no:cacheprovider tests`：

- 不带 `data/`：815 通过，624 跳过（约 100 秒）。
- 带原项目的数据，分组跑：约 1400 项通过。没有通过的 8 项都在 `tests/test_ident.py`：7 项是校验辨识结果与脚本哈希一致，
  整理时改过脚本注释，重新辨识后会恢复；1 项是油耗回放（`test_online_fuel_replays_the_six_drives`），原项目里同样不通过。
- `tests/p6/test_p6_scenarios.py`（新栈跑完整模拟场景，每个最长 10 分钟）这次没有跑。
- 带数据时 `test_routegeo.py` 的 S3 用例很慢，需要十几分钟。

其他：

- 插件：旧栈在游戏里用过。
- 新栈：在游戏里只做过规划、安全停车和按键延迟测量，没有驾驶。
- 辨识只覆盖一台车，最高约 63 km/h。高速公路速度、第二种载重、倒车都没有数据。
- 本目录是整理后的副本，整理后没有再连游戏运行。

## 没有收录

- 地图数据、游戏定义和原文、日志、截图、快照、辨识结果。
- 两个插件的 DLL。
- 车身尺寸提取脚本：依赖 GPL 项目的格式知识，改为手工填写。
- 依赖录制数据或整张地图的测试，以及一次性分析脚本。
- `ppd_spawns.json` 和 `ppd_triggers.json` 的生成脚本：原项目没有留下，只写了格式。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，以下除外，全文和其他来源见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- `plugin/sdk/`：SCS Software 的 SDK 头文件，许可见目录里的 `sdk_license.txt`。
- CityHash 的 Python 移植和 ETS2LA 插件的共享内存布局：均为 MIT。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
