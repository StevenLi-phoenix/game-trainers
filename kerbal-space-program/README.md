# Kerbal Space Program：MCP 控制器、kOS 飞控与插件

用命令行、MCP 和 kOS 脚本操作《坎巴拉太空计划》：读档、造船、发射、入轨、登月、海上回收、塔架接箭。适配 **KSP 1.12.5**，分两套，互不依赖：

| 目录 | 环境 | 结果 |
|---|---|---|
| [`rss-ro/`](rss-ro/) | RSS / RO（真实太阳系、真实引擎） | 载人登月往返、猎鹰九号落船、中继星组网、超重助推器塔接都在游戏里完成过 |
| [`stock-eve/`](stock-eve/) | 原版零件 + Deadly Reentry，生涯存档 | Eve 载人往返**没有完成**。登陆和出舱做到过，但没能从表面飞回轨道 |

全程没有用无敌、无限燃料或改存档。飞行中反复读取快速存档，部分任务的两级是从同一个分离快照分两次飞的。

做法和踩过的坑见 [docs/notes.md](docs/notes.md)。

## 使用前：关闭联网上传

KSP 是单机游戏，Steam 商店页没有列出联机、排行榜和成就，但有云存档和创意工坊，游戏本体还有统计上传和更新检查。

| 项目 | 做法 | 核实程度 |
|---|---|---|
| Steam 云存档 | Steam 库 → 右键游戏 → 属性 → 通用，关掉云存档 | 商店页列有 Steam Cloud；没有核实它同步哪些文件 |
| 统计上传（Unity Analytics） | 主菜单的“Unity Analytics”隐私弹窗里有按钮，会打开 Unity 的网页，在那里选择退出。弹窗不再出现时，关掉游戏，把游戏目录 `settings.cfg` 的 `SHOW_ANALYTICS_DIALOG` 改成 `True`，下次启动会再弹 | 1.12.5 程序里确有这套上传：启动时发送系统、CPU、内存、显卡、分辨率等，另有合同、进度、任务、造船一类事件。退出后是否完全停发没有实测，有玩家反映仍会联系服务器 |
| 更新检查 | `settings.cfg` 里 `CHECK_FOR_UPDATES = False` | 已从程序确认：默认开，启动时向 kerbalspaceprogram.com 取版本文件 |
| 创意工坊 | 不要在游戏里把船或任务导出到工坊 | 只有主动导出才上传 |
| mod 自带的更新检查 | KSP-AVC、MiniAVC 会联网查版本，不需要就别装 | 具体开关位置没有核实 |

统计上传没有找到能确认彻底关掉的选项。要确保不外传，用 Steam 菜单“转至离线”运行，并在防火墙里禁止 `KSP_x64.exe` 出站。

- 防火墙不要拦本机回环地址，否则控制器连不上。
- 这里的 mod 只监听 `127.0.0.1`（5420、5421），不向外发数据。kOS 的 telnet 也应只绑定 `127.0.0.1`，它没有密码。
- 只用于离线单机。没有在任何多人 mod 里测试过，不要这样用。

## 目录

### rss-ro

| 路径 | 类别 | 作用 |
|---|---|---|
| `tools/ksp_game.py` + `mods/GameRemote` | MCP / 命令行 + C# 插件 | 读档、开船档、上台、分级、快存快读、时间加速、零件菜单、设置、回收 |
| `tools/ksp_camera.py` + `mods/CameraRemote` | MCP / 命令行 + C# 插件 | 控制镜头、截图 |
| `mods/kOSNative` | C# 插件 | 让 kOS 调用编译好的 C# / C++ 算法，换算法不用重启游戏 |
| `mods/StockDeltaVFix` | C# 插件 | 修正 RO 下原版界面的 Δv 显示 |
| `mods/MechJebFork` | GPL-3.0 补丁 | MechJeb 上升参数优化；后台计算空引用修复 |
| `mods/kOSFork` | GPL-3.0 补丁 | kOS 惯量坐标系修复；零件温度字段 |
| `mods/DroneShip`、`EarthCityLights`、`StarshipPlumes`、`FalconLegSpring` | 配置 / 生成脚本 | 回收船位置、城市灯光、星舰高空尾焰、猎鹰支腿弹簧 |
| `tools/luna` | 船档生成 + kOS | 载人登月，从上升到再入 |
| `tools/ocean` | kOS + C# 模型 | 一级落船飞控、闭环仿真、载荷搜索 |
| `tools/starship` | 船档生成 + kOS + C# 模型 | V3 星舰上升、入轨、放载荷、助推器返场和塔接 |
| `tools/relay` | kOS | 三颗同步轨道中继星 |
| `tools/*.ps1`、`terminal.py`、`native_build.py`、`steam_launch` | 工具 | 截图、窗口、备份、连 kOS 终端、编译算法、从 Steam 启动游戏副本 |
| `rss-ro-mods.ckan` | mod 列表 | 用 CKAN 导入 |

### stock-eve

| 路径 | 作用 |
|---|---|
| `design/` | 船档生成器（`craftgen.py`、`build_eve*.py`）和仿真：起飞、再入、气动减速、转移窗口、选址 |
| `kos/` | 飞行脚本：上升、逃逸、修正、捕获、离轨、着陆、起飞、交会 |
| `tools/` | `kosd.py` 常驻 telnet 桥，`cfgparse.py` 从游戏生成零件表，`waitfor.sh` 等日志 |

## 安装和使用

需要 Windows、Python 3.11 以上、[uv](https://docs.astral.sh/uv/)（MCP 用）和 .NET SDK（编译插件用）。仓库不带 DLL。

先设游戏目录，不设时用标准 Steam 路径。脚本读 `KSP_DIR`，C# 工程读 `KspDir`：

```powershell
$env:KSP_DIR = "D:\你的\Kerbal Space Program"
$env:KspDir  = $env:KSP_DIR
```

### 控制器和 MCP

```powershell
cd rss-ro
dotnet build -c Release mods/GameRemote/src
dotnet build -c Release mods/CameraRemote/src
```

把 `mods/GameRemote/GameData/GameRemote`、`mods/CameraRemote/GameData/CameraRemote` 复制到游戏的 `GameData`，启动游戏：

```powershell
python tools/ksp_game.py game          # 当前场景、存档、弹窗
python tools/ksp_game.py --help        # 全部命令
python tools/ksp_camera.py state
```

MCP 服务的启动命令是 `uv run tools/ksp_game.py mcp` 和 `uv run tools/ksp_camera.py mcp`，在你的 MCP 客户端里登记。工具有 `game_query`、`game_action`，以及 `camera_state`、`camera_targets`、`camera_set`、`camera_stop`、`camera_screenshot`。会丢进度或覆盖文件的命令要加 `--confirm`。

这两个插件只依赖 KSP 本体，但只在 RSS/RO 环境里用过。

### 任务脚本

先装 `rss-ro-mods.ckan` 里的 mod。星舰还要手动装 StarshipLaunchExpansion 的 `Experimental` 分支。除最后一条外都会往游戏目录写文件，运行前先备份存档：

```powershell
python -X utf8 tools/luna/luna.py --install 存档名          # 登月火箭 + 启动脚本
python -X utf8 tools/ocean/build.py --native                # 落船飞控 + 弹道算法
python -X utf8 tools/starship/craft.py --payload 50 --install 存档名
python -X utf8 tools/starship/build.py --native             # 星舰脚本 + 算法
python -X utf8 tools/ocean/loop.py                          # 离线闭环仿真，不需要游戏
```

- `--native` 编译的算法要靠 `mods/kOSNative` 调用，先编译并装好它。
- `craft.py` 的塔架摆位读自 FrikyMediaLP 的 `Starship - Cargo.craft`，读模型要 `io_object_mu`。自己下载后用环境变量 `STARSHIP_TOWER_CRAFT`、`IO_OBJECT_MU` 指定；不要塔架就加 `--no-tower`。
- 星舰脚本按**中文界面**的按钮名找零件事件（如“启动引擎”“下一个引擎模式”）。其他语言要先改 `ks/` 里的这些字。
- `tools/luna/trajectory.py` 是轨道计算库，不能单独运行，用的时候 import；需要 numpy 和 scipy。

### stock-eve

```powershell
cd stock-eve
python tools/cfgparse.py               # 从自己的游戏生成 design/parts.json
python design/build_eve11.py lander.craft tug.craft
python tools/kosd.py                   # 连上 kOS，命令写 run/cmd.txt，输出在 run/
```

把 `kos/*.ks` 复制到游戏的 `Ships/Script/llm/`，在 kOS 里 `RUNPATH("0:/llm/esetup.ks").` 装到处理器本地卷。

## 验证到什么程度

**在游戏里完成过**

- 登月：1 名乘员，月面 31.30°S 124.16°W，全程 8 天 23 小时，返回并回收。
- 猎鹰九号：24.80 t 载荷入 142 × 154 km 轨道，一级落在回收船上，离船心 5.4 m，28 件完整。
- 中继星：三颗同步轨道卫星，南北纬 45° 以内全天有信号（按实测轨道计算）。
- 星舰：带 50 t 载荷入 196.7 × 200.0 km 轨道并放出；助推器被塔接住一次，那次是从 60 km 高度的快照接着飞的。

**整理后在副本上跑过**：四个 C# 插件编译 0 警告 0 错误，三套离线测试通过；四个补丁能干净打上；两个 MCP 能启动并列出工具；船档生成、算法编译、落船闭环仿真、Eve 船档和主要仿真能运行。整理后的脚本没有重新进游戏飞。

**没有验证**

- `sh_down.ks`（飞船再入和塔接）写好了，没飞过。
- MechJeb 优化出的参数没有实飞对比。
- 城市灯光和支腿弹簧只做过离线核对或仿真。
- `relaynet.ks` 的二级直送构型没飞过，飞过的是带第三级的构型。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，下表标为 GPL 的部分和 `EarthCityLights/build.py` 里的公式除外。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。

| 来源 | 许可 | 这里怎么用 |
|---|---|---|
| [MechJeb2](https://github.com/MuMech/MechJeb2) 2.15.4.1 | GPL-3.0 | `mods/MechJebFork` 的两个补丁，**按 GPL-3.0，不受根目录 MIT 覆盖**，附全文；StockDeltaVFix 编译时引用 |
| [kOS](https://github.com/KSP-KOS/KOS) 1.6.0.1 | GPL-3.0 | `mods/kOSFork` 的两个补丁，**同上**；kOSNative 编译时引用 |
| [EVE](https://github.com/LGhassen/EnvironmentalVisualEnhancements) 的 `FastMath.cginc` | MIT | `EarthCityLights/build.py` 用了反正切近似公式，许可全文在该目录 |
| NASA Black Marble 2016 | NASA 公开数据 | 城市灯光贴图的来源，不随仓库提供 |
| [Starship-KSP-Crafts](https://github.com/FrikyMediaLP/Starship-KSP-Crafts) | GPL-3.0 | 只在运行时读取你下载的船档，不收录 |
| [io_object_mu](https://github.com/taniwha/io_object_mu) | GPL-2.0 | 运行时调用，不收录 |
| Harmony | MIT | StockDeltaVFix 引用 |

`StockDeltaVFix` 和 `kOSNative` 的源码是自己写的，但编译结果链接了 GPL-3.0 程序集。要分发 DLL 就按 GPL-3.0 处理。

## 没收录什么

- 编译好的 DLL、贴图、模型、`.craft`、存档、日志、截图。
- `stock-eve/design/parts.json`：游戏数据，用 `cfgparse.py` 生成。
- `StarshipPlumes` 的 `Templates.cfg`：衍生自 Waterfall 模板，用该目录的 `build.py --install` 生成。
- `EarthCities.dds`：约 179 MB，用 `EarthCityLights/build.py` 生成。
- 猎鹰九号的造船和上升脚本。`ocean/`、`relay/` 从分离或入轨之后接手，前面的火箭和上升程序要自己准备。
- Eve 任务的再入热模型：移植自游戏的热计算代码，只在笔记里写结论。
- Eve 任务的旧版登陆器和一次性诊断脚本。
