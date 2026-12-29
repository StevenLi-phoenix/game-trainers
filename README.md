![](./assets/hero.svg)

# game-trainers

想给单机游戏写修改器、让程序替你玩，或者看懂一个存档格式？这里是十一款游戏的现成源码和踩坑记录：修改器、控制器 / MCP、自动玩的 bot 和存档工具。每个目录独立，带自己的说明和一份经验文档。

*Personal tools for eleven games: trainers, in-game controllers (MCP / CLI), bots and save-file tools. Each folder is self-contained; project docs are in Chinese. More may be added from time to time; no promise of maintenance or support.*

> [!WARNING]
> **使用前先手动关闭联网上传：云存档同步、排行榜、成就、联机。只在离线单机下使用。** 每款游戏具体关哪几项、在哪里关，写在各目录 README 的“使用前：关闭联网上传”一节。
>
> **君子协议：这些工具主要用于单人战役和单机游玩，请不要拿来作弊、联机或打排行榜。** 工具不会替你完全断网。
>
> 按“现状”（as is）提供，不作任何担保。会不定期增加内容，不保证维护和支持。请勿滥用，不要用于联机对战、排行榜或影响其他玩家。请自行遵守各游戏的服务条款，后果自负。与各游戏厂商无关。
>
> **Before use, turn off online uploads yourself: cloud saves, leaderboards, achievements and multiplayer. Offline single-player only.** Each project's README lists what to turn off.
>
> **Gentlemen's agreement: for campaign and solo play. Please do not use these to cheat, play online or climb leaderboards.** The tools do not fully cut network access.
>
> Provided "as is", without warranty of any kind. Content may be added from time to time; maintenance and support are not guaranteed. Do not abuse it: no online play, no leaderboards, nothing that affects other players. You are responsible for following each game's terms of service and for the consequences. Not affiliated with any game company.
>
> 完整说明 / Full text: [DISCLAIMER.md](DISCLAIMER.md) · [LICENSE](LICENSE)

## 目录

| 目录 | 游戏 | 类别 | 内容 | 适用版本 |
|---|---|---|---|---|
| [ace-combat-8](ace-combat-8/) | ACE COMBAT 8 | 修改器 | UE4SS Lua Mod，强化玩家机体的锁定、导弹和无人机 | build 27524536 |
| [f1-manager-24](f1-manager-24/) | F1 Manager 2024 | 修改器 | 存档编辑器（本地网页界面）和比赛周末一键调校 | 1.11.0，buildid 17356935 |
| [lobotomy-corporation](lobotomy-corporation/) | 脑叶公司 | 控制器 / MCP、bot | BepInEx 插件、CLI、MCP 和自动打法，用它打到了真结局 | 1.0.2.13f1 |
| [transport-fever](transport-fever/) | 狂飙运输 2 / 3 | 控制器 / MCP | 游戏内 Lua 桥，选线、修路、买车、看数据 | TF2 build 35924，TF3 build 40464 |
| [nimby-rails](nimby-rails/) | NIMBY Rails | 控制器 / MCP、存档工具 | 运行时建线、排班；离线读写存档 | 1.19.10，存档格式 230 |
| [kerbal-space-program](kerbal-space-program/) | 坎巴拉太空计划 | 控制器 / MCP、Mod | RSS/RO 环境的操控和相机 MCP、插件、kOS 飞行脚本；原版 Eve 任务（未完成） | 1.12.5 |
| [pukey-goddess-shot-trick](pukey-goddess-shot-trick/) | 酒鬼女神的酒诡 | 控制器 / MCP、bot | UE4SS 桥、自动打法和胜率模拟器；没有通关 | 1.0.2，build 27430232 |
| [how-to-fish](how-to-fish/) | How to Fish | bot | BepInEx 桥接插件和自动通关脚本 | 2026 年 11 月中旬版 |
| [euro-truck-simulator-2](euro-truck-simulator-2/) | 欧洲卡车模拟 2 | bot | 自动驾驶和离线模拟器，研究代码，不能无人值守。不要用于 TruckersMP、Convoy 等联机 | 1.62.3.3 |
| [balatro](balatro/) | Balatro | bot | 金注规则 bot，模拟器和真实游戏共用一套策略；没有赢下金注 | balatro-agent v0.2.6 |
| [door-kickers-2](door-kickers-2/) | 破门而入 2 | 实验 | **未完成**：地图解析、只读时钟和未训练的强化学习组件 | v1.12，build 20072026 |

经验文档在各目录的 `docs/notes.md`。

## 通用经验

- **先确认数值在哪一层生效。** 默认对象、难度表、逐级参数表、存档数据库、运行时副本可能同时存着同一个数。写进去、回读一致，仍可能不是游戏正在用的那一份。
- **让游戏自己执行操作。** 控制器调用游戏的命令或按钮处理函数，校验和花费就由游戏负责，比直接改数值安全。
- **超时按“结果未知”处理。** 先查实际状态再决定，不自动重试。
- **能用特征认就不用地址认。** 固定偏移在游戏更新后会失效。必须用偏移时，先核对 exe 哈希，不符就拒绝运行。
- **动存档前备份，写入前核对原档没变。** 零改动往返逐字节一致，是能不能写存档的第一道门槛。
- **把“验证过”和“推断”分开写。** 各目录的文档都按这个标准标注。

## 仓库里没有什么

不含游戏资产、解包数据表、反编译代码、存档、日志和第三方二进制。需要的数据由脚本从你自己的游戏文件生成。

ACE COMBAT 8 的启动器不经过 EasyAntiCheat，只用于单人战役，联机前要先用 `-Clean` 恢复原版。其他项目没有绕过反作弊的代码。

游戏更新后工具可能失效，适用版本见各目录。

## 怎么加一个新游戏

1. **建目录**，用英文短横线命名，互相独立：

   ```
   <game-name>/
   ├─ README.md
   ├─ docs/notes.md    经验：数据在哪、踩过的坑、怎么验证
   ├─ .gitignore       存档、日志、导出的数据、构建产物
   └─ 源码、测试
   ```

2. **README 必写**：用途；适用的游戏版本；“使用前：关闭联网上传”，写清关哪几项、在哪里关，没核实到的照实写；怎么安装；怎么恢复原版；哪些验证过、哪些没有；第三方来源和许可。
3. **只放自己写的东西**。游戏资产、解包数据、反编译代码、存档、日志、截图、第三方二进制都不放，改为提供从自己的游戏生成的脚本。第三方代码先核对许可，再署名。
4. **发布前扫描隐私**，工作树和要推送的全部 git 历史都要查：
   - 姓名、邮箱、用户名、主机名、Steam ID、存档名；
   - 本机绝对路径、内网域名和 IP、密钥和令牌；
   - 二进制里的字符串（如 PDB 路径）和图片元数据；
   - 提交的作者和提交者邮箱，要用 GitHub 的 noreply 地址。
5. 在上面的目录表加一行，有第三方许可例外就补进“许可”，再更新 [CHANGELOG.md](CHANGELOG.md)。

## 许可

作者自己写的内容用 [MIT](LICENSE)。以下部分保留各自的许可，不受根目录的 MIT 覆盖：

- `kerbal-space-program/rss-ro/mods/MechJebFork/` 和 `kOSFork/`：对 MechJeb2、kOS 的补丁，**GPL-3.0**，全文在各自目录。
- `kerbal-space-program/rss-ro/mods/EarthCityLights/build.py`：用到 EVE 的公式（MIT），许可在同目录。
- `kerbal-space-program/rss-ro/mods/` 里的 StockDeltaVFix 和 kOSNative：源码由作者编写，但编译时链接 GPL 程序集。分发编译结果要按 GPL-3.0。
- `balatro/laya_player/`：来自 laya-balatro（MIT），许可在同目录。
- `balatro/goldbot/mod/balatro-agent-engine-state.patch`：对 balatro-agent（MIT，4rcadia）的修改，原许可在同目录。
- `nimby-rails/save/q.overpass` 查询到的 OpenStreetMap 数据按 ODbL 授权；仓库不含地图数据。
- `euro-truck-simulator-2/plugin/sdk/`：SCS SDK 头文件，许可见目录里的 `sdk_license.txt`；CityHash 移植和 ETS2LA 插件接口（均 MIT）见 [THIRD_PARTY.md](euro-truck-simulator-2/THIRD_PARTY.md)。

其他依赖和参考项目的来源写在各目录的 README 里。

游戏名称和商标归各自权利人所有。

## 致谢

- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写。提交记录写明型号的有：F1 Manager 2024 用 Claude Opus 5.6，脑叶公司和 Balatro 用 Claude Opus 5.5；其余项目没有写明型号。
- 本仓库的整理和经验文档：Claude Opus 5.6。
- 依赖和参考的开源项目见各目录。
