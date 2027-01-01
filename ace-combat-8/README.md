![](./assets/hero.svg)

# ACE COMBAT 8：OP 机体

强化玩家所有机体的离线单机 Mod：超远锁定、多目标齐射、长时间追踪、几乎无冷却。敌机和僚机不受影响。

*Offline, single-player-only UE4SS Lua mod that overpowers every player aircraft.*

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

数值都在 `mod/Scripts/config.lua`，重新运行启动器后生效。想边飞边调，就改游戏目录里的那份：`Game\Binaries\Win64\ue4ss\Mods\AC8OP\Scripts\config.lua`，存盘后约 1 秒生效。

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

4. 启动并登录 Steam（建议转至离线），双击 `Launch-AC8-OP.cmd`。它会备份存档、把 Mod 复制进游戏目录，然后启动游戏。
5. 以后每次都用它启动。也可以在 Steam 启动选项里填 `"<本目录>\Launch-AC8-OP.cmd" --steam %command%`。

启动器从 Steam 的库列表里找游戏。找不到时在命令行指定：`Launch-AC8-OP.cmd -GamePath "游戏目录"`。只想检查环境、不写文件：`Launch-AC8-OP.cmd -CheckOnly`。

## 卸载

1. 退出游戏，运行 `Launch-AC8-OP.cmd -Clean`。它只删自己放进去的 `dwmapi.dll` 和 `ue4ss` 目录，靠比对本目录 `ue4ss/` 里的文件来识别，所以清理完之前不要删本目录。
2. 删掉本目录。存档备份在其中的 `save-backup/`，需要的话先移走。

## 限制

- 只用于单人战役。启动器不经过 EasyAntiCheat，联机前先用 `-Clean` 恢复原版，再从 Steam 正常启动。
- 它不会断网。玩之前把 Steam 转为离线，并关掉这个游戏的 Steam 云存档。离线时得到的成就，重新上线后仍可能补传。
- 只在 Steam build 27524536 上用过，游戏更新后可能失效。没有生效时，看游戏目录里的 `Game\Binaries\Win64\ue4ss\UE4SS.log`，搜 `[AC8OP]`。

[开发文档](docs/development.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS)（MIT）：Mod 加载器。
- [AC8-PGM](https://github.com/JustMonika24769/AC8-PGM)（MIT）和 [AC8-Integrated-Mod](https://github.com/CreeperUX/AC8-Integrated-Mod)（自有代码为 MIT，第三方部分见其说明）：字段语义参考，没有使用它们的代码。

ACE COMBAT 及相关名称是 BANDAI NAMCO Entertainment 的商标。
