# 欧洲卡车模拟 2：自动驾驶

一个 Python 程序加一个 SCS SDK 插件：读取遥测和地图，规划路线，控制油门、刹车和方向，并操作接单、休息、卸货界面。附带一个不需要游戏的离线模拟器。

**研究代码，不能无人值守。** 旧驾驶栈只有 1 次完整交货的记录，碰撞和卡住很常见；新驾驶栈还没有在游戏里开过一趟，默认不驾驶。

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

**4. 辨识数据和快照**：按[开发文档](docs/development.md)的“生成数据”一节得到。没有它们时，遥测、地图和规划仍能用，驾驶会拒绝启动。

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

## 限制

- **不要在 TruckersMP、Convoy 或 World of Trucks 里使用**，会影响别人，也可能被封号。程序不会检测自己是否处于联机。
- 用专门新建的档案，不登录 World of Trucks，不勾选 Use Steam Cloud，并先备份“文档\Euro Truck Simulator 2”。
- `run` 会在游戏里接单、花钱、睡觉、叫拖车，这些都会写进存档。

[开发文档](docs/development.md) · [经验](docs/notes.md) · [结构](docs/architecture.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，以下除外，全文和其他来源见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- `plugin/sdk/`：SCS Software 的 SDK 头文件，许可见目录里的 `sdk_license.txt`。
- CityHash 的 Python 移植和 ETS2LA 插件的共享内存布局：均为 MIT。
