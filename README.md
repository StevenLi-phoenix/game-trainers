![](./assets/hero.svg)

# game-trainers

单机游戏的修改器、游戏内控制器（MCP / CLI）、自动打法和存档工具。每个目录对应一个游戏，可以单独使用。

| 游戏 | 能做什么 | 适用版本 |
|---|---|---|
| [ACE COMBAT 8](ace-combat-8/) | 修改器：强化玩家机体的锁定、导弹和无人机 | build 27524536 |
| [F1 Manager 2024](f1-manager-24/) | 修改器：存档编辑器，比赛周末一键调校 | 1.11.0（build 17356935） |
| [脑叶公司](lobotomy-corporation/) | 控制器和自动打法，打到了真结局 | 1.0.2.13f1 |
| [狂飙运输 2 / 3](transport-fever/) | 控制器：选线、修路、买车、看数据 | 2：build 35924，3：build 40464 |
| [NIMBY Rails](nimby-rails/) | 控制器：建线、排班；离线读写存档 | 1.19.10，存档格式 230 |
| [坎巴拉太空计划](kerbal-space-program/) | 控制器、插件和 kOS 飞行脚本：登月、回收、塔架接箭 | 1.12.5 |
| [酒鬼女神的酒诡](pukey-goddess-shot-trick/) | 控制器、自动打法和胜率模拟器，没有通关 | 1.0.2（build 27430232） |
| [How to Fish](how-to-fish/) | 自动通关 | 2026 年 11 月中旬版 |
| [欧洲卡车模拟 2](euro-truck-simulator-2/) | 自动驾驶和离线模拟器，不能无人值守 | 1.62.3.3 |
| [Balatro](balatro/) | 金注自动打法和模拟器，没有赢下金注 | balatro-agent v0.2.6 |
| [破门而入 2](door-kickers-2/) | 未完成：地图解析、只读时钟、未训练的强化学习组件 | v1.12（build 20072026） |

## 使用须知

- 只用于离线单机。使用前关掉云存档和其他联网上传，具体关哪几项见各目录。
- 动存档前先备份。游戏更新后工具可能失效，适用版本见上表。
- 按现状提供，不作担保。完整声明（中英文）见 [DISCLAIMER.md](DISCLAIMER.md)。

仓库不含游戏资产、反编译代码和存档，需要的数据由脚本从你自己的游戏生成。

[开发文档](docs/development.md) · [更新记录](CHANGELOG.md)

## 许可

[MIT](LICENSE)。第三方代码和例外见各目录 README。游戏名称和商标归各自权利人所有。
