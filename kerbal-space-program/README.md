# 坎巴拉太空计划：控制器、插件和 kOS 飞控

用命令行、MCP 和 kOS 脚本操作 KSP 1.12.5：读档、造船、发射、入轨、登月、海上回收、塔架接箭。分两套，互不依赖：

| 目录 | 环境 | 结果 |
|---|---|---|
| [`rss-ro/`](rss-ro/) | RSS / RO（真实太阳系、真实引擎） | 完成过载人登月往返、猎鹰九号落船、中继星组网、超重助推器塔接 |
| [`stock-eve/`](stock-eve/) | 原版零件 + Deadly Reentry | Eve 载人往返**没有完成**，没能从表面飞回轨道 |

没有用无敌、无限燃料或改存档，飞行中反复读取快速存档。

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

## 限制

- 只用于离线单机。先关掉 Steam 云存档，并备份存档。
- KSP 自带统计上传和更新检查，关法见[开发文档](docs/development.md)。要确保不外传，就在防火墙里禁止 `KSP_x64.exe` 出站，但不要拦本机回环地址。
- 插件监听 `127.0.0.1`（5420、5421）。kOS 的 telnet 没有密码，也只应绑定 `127.0.0.1`。
- 猎鹰九号的火箭和上升程序没有收录，`ocean/`、`relay/` 从分离或入轨之后接手。

[开发文档](docs/development.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，下表标为 GPL 的部分和 `EarthCityLights/build.py` 里的公式除外。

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
