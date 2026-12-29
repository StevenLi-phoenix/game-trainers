![](./assets/hero.svg)

# ACE COMBAT 8：OP 机体

ACE COMBAT 8 的离线单机强化 Mod：超远锁定、多目标齐射、长时间高速追踪、无冷却。对玩家开的所有机体生效，敌机和僚机用另一套武器，不受影响。

*An offline, single-player-only UE4SS Lua mod for ACE COMBAT 8 that overpowers every player aircraft: 50 km all-aspect lock, 8-target salvos, near-zero reload. Not for multiplayer.*

> **只能单机使用，联机前必须先卸载。** 这款游戏带 EasyAntiCheat，装着 Mod 正常启动有被拦截或封号的风险。作者自用的启动脚本会跳过 EasyAntiCheat，这部分没有公开，本仓库也不提供替代办法。所以这里主要是源码存档，不保证能直接玩。
>
> 这是个人项目的存档，不再维护。与 BANDAI NAMCO Entertainment 无关，也未经其认可。

## 适用版本

- Steam 版 ACE COMBAT 8，AppID 2288340，在 build 27524536 上实机使用过。其他版本没有测试。
- Windows，自带的 Windows PowerShell 5.1 即可。
- [UE4SS v4.0.0](https://github.com/UE4SS-RE/RE-UE4SS/releases/tag/v4.0.0)，需要自己下载，本仓库不附带。

## 使用前：关闭联网上传

游戏有在线对战、在线合作、Steam 成就和 Steam 云存档。

- **联机**：不要进入任何在线模式。联机前先运行 `Install-AC8-OP.cmd -Clean` 卸载。
- **Steam 云**：Steam 库 → 右键游戏 → 属性 → 通用，关掉云存档。
- **成就和其他在线数据**：没有核实到游戏内的开关。可以用 Steam 菜单里的“转至离线”；重新上线后，离线期间的成就仍可能同步。

## 安装

1. 下载本仓库，把 `ace-combat-8` 文件夹放到游戏目录以外的任意位置。下文的“本目录”都指它。
2. 从 UE4SS v4.0.0 发布页下载 `UE4SS_v4.0.0.zip`，只取下面几个文件，在本目录里放成这样（不要把压缩包自带的 `Mods` 放进来）：

   ```
   ue4ss/
   ├─ dwmapi.dll
   └─ ue4ss/
      ├─ UE4SS.dll
      ├─ UE4SS-settings.ini
      └─ LICENSE
   ```

3. 用文本编辑器修改 `UE4SS-settings.ini`。作者使用的设置与官方默认值有这几处不同：

   | 设置 | 值 |
   |---|---|
   | `bUseUObjectArrayCache` | `false` |
   | `ConsoleEnabled` | `0` |
   | `GuiConsoleEnabled` | `0` |
   | `GuiConsoleVisible` | `0` |
   | `MaxMemoryUsageDuringAssetLoading` | `80` |

4. 退出游戏，双击 `Install-AC8-OP.cmd`。它会备份存档，再把 Mod 复制进游戏目录，不启动游戏。改过配置后重新运行一次即可更新。
5. Mod 只在战役和自由任务里使用。

安装器从 Steam 的库列表里找游戏。找不到时在命令行指定：`Install-AC8-OP.cmd -GamePath "游戏目录"`。只想检查环境、不写文件：`Install-AC8-OP.cmd -CheckOnly`。

## 卸载

1. 退出游戏，运行 `Install-AC8-OP.cmd -Clean`。它只删自己放进去的 `dwmapi.dll` 和 `ue4ss` 目录，靠比对本目录 `ue4ss/` 里的文件来识别，所以清理完之前不要删本目录。
2. 删掉本目录。存档备份在其中的 `save-backup/`，需要的话先移走。

## 改了什么

| | Mod | 原版 |
|---|---|---|
| 锁定距离 | 50 km | 2–10 km |
| 锁定范围 | 全向 | 机头 ±27.5–45°，QAAM ±120° |
| 同时锁定 | 8 个 | 多数为 1–6 个 |
| 追踪时间 | 60 秒 | 9–25 秒 |
| 导弹极速 | 至少 4500 km/h | 3600–8000 km/h |
| 发射方式 | 向上弹出再转向 | 向前直射 |
| 武器装填 | 0.05 秒 | 4–42 秒 |
| 热焰弹装填 | 1 秒 | 30 秒 |
| X-40 极速 / 加速 | 6000 km/h（加力约 7200）/ 4 倍 | 2850 km/h（加力约 3420） |
| UAVT 无人机 | 8 架、8 目标 | 4 架、4 目标 |
| 标准导弹备弹 | 无限 | 有限 |
| 4/6/8AAM、LAAM、4/6/8AGM、LAGM 备弹 | 9999 | 十几到几十发 |

数值都在 `mod/Scripts/config.lua`，重新运行安装器后生效。想边飞边调，就改游戏目录里的那份：`Game\Binaries\Win64\ue4ss\Mods\AC8OP\Scripts\config.lua`，存盘后约 1 秒生效。

## 工作方式与限制

- 用 UE4SS 在内存里改武器默认对象、难度表和机体参数表，每个字段写入后回读核对。游戏原有的文件不改动。
- 进入联机地图时 Mod 会把数值还原成原版。这是最后一道保险，只在模拟测试里验证过，不能代替卸载。
- 每次安装前把存档备份到 `save-backup/`（回放除外）。
- 游戏更新后如果没有生效，看游戏目录里的 `Game\Binaries\Win64\ue4ss\UE4SS.log`，搜 `[AC8OP]`。下次安装或 `-Clean` 时，这份日志会归档到本目录的 `logs/`。日志里有本机路径，发给别人前先检查。

## 开发

Mod 是纯 Lua，不需要编译。改完 `mod/Scripts/` 后重新运行安装器即可。

| 文件 | 作用 |
|---|---|
| `config.lua` | 所有可调参数 |
| `rules.lua` | 把参数换算成“字段 → 新值”的规则 |
| `patcher.lua` | 写入、回读核对、还原 |
| `targeting.lua` | 自动跳过已有足够导弹在飞的目标 |
| `effects.lua` | 尾烟时长与飞行记录 |
| `planes.lua` | 机体参数表的读写 |
| `weapons.lua`、`specials.lua` | 要改的武器、机体参数表的资源路径，以及各机体的特殊武器槽位 |

`uv run --with lupa python tests/test_mod.py`（在本目录里运行）在模拟的 UE4SS 环境里跑测试，不需要游戏。测试用的是合成数值，本仓库不含游戏资产或导出的数据表。

字段含义、踩过的坑和验证方法见 [docs/notes.md](docs/notes.md)。

## 致谢

- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS)（MIT）：Mod 加载器。
- [AC8-PGM](https://github.com/JustMonika24769/AC8-PGM)（MIT）和 [AC8-Integrated-Mod](https://github.com/CreeperUX/AC8-Integrated-Mod)（自有代码为 MIT，第三方部分见其说明）：字段语义参考，没有使用它们的代码。

ACE COMBAT 及相关名称是 BANDAI NAMCO Entertainment 的商标。
