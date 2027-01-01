# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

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

## 没收录什么

- 编译好的 DLL、贴图、模型、`.craft`、存档、日志、截图。
- `stock-eve/design/parts.json`：游戏数据，用 `cfgparse.py` 生成。
- `StarshipPlumes` 的 `Templates.cfg`：衍生自 Waterfall 模板，用该目录的 `build.py --install` 生成。
- `EarthCities.dds`：约 179 MB，用 `EarthCityLights/build.py` 生成。
- 猎鹰九号的造船和上升脚本。`ocean/`、`relay/` 从分离或入轨之后接手，前面的火箭和上升程序要自己准备。
- Eve 任务的再入热模型：移植自游戏的热计算代码，只在笔记里写结论。
- Eve 任务的旧版登陆器和一次性诊断脚本。
