# 破门而入 2：实时指挥

给每个队员单独下令，不经过鼠标、镜头和选中状态。几个控制者可以同时连进同一局，各管各的人，不用暂停。控制者可以是脚本、训练出来的策略，也可以是大模型（[怎么让大模型打](#让大模型打)）。

```text
1: to 3.1 -7 left, kick on A, flash, enter right, face 8 -4
2: to 3.1 -7 right, wait A, enter left
5: run, to -20 21, loud, face 49 -3
```

- 地方都用地图坐标说，点在门、窗、人身上就是指它。路线可以自己一点一点画，逐段指定朝哪边；也可以让程序画，贴墙走、绕开门窗正面。
- 玩家能点的都能用一行命令下：开门和爆破、投掷、压制、架枪、换弹、蹲伏、静默、口令、人质和拆弹、狙击手。
- 队员的反应和手动操作一样：手动玩时换弹会打断瞄准，这里也会，并在回执里说明。
- 战报记录谁在哪受伤、被谁打中、闪光弹闪到谁、哪扇门被别人打开、动作为什么没做成、为什么输。
- 每帧推送战场状态。迷雾里的人不给。
- 镜头可以自动跟着交火走。游戏窗口留在后台，不占用你的鼠标和键盘。
- 用存档的副本打，原存档只读。

## 安装

需要 Windows、Steam 版游戏、Python 3.12 以上（只用标准库；截图要 Pillow），以及 [MSYS2](https://www.msys2.org/) 的 MinGW-w64 `g++`，在 PATH 里或写进环境变量 `CXX`。

## 使用

先启动 Steam，在 `live` 目录运行：

```powershell
python game.py start --place 0,0,1280,720    # 开游戏并装插件，第一次会自动编译；--new 从空档开始
python squad.py missions                     # 关卡列表、星数、哪些包锁着
python squad.py skip-tutorials               # 可选：把三个教学关记成三星完成（只改存档副本）
python squad.py enter 2                      # 进第 2 号关卡，用上次的队伍，停在 0 秒
python squad.py map                          # 门、窗的坐标
python squad.py chart map.png                # 带坐标刻度的整张地图
python squad.py coverage now cover.png       # 全队此刻的警戒范围；大模型里还能看口令时刻和走完时
python squad.py say "1: to 3.1 -7 left" "2: to 3.1 -7 right"
python squad.py resume
python squad.py report                       # 眼前的情况
python squad.py log                          # 从开局到现在的战报
python game.py stop
```

进关前选人、换装备：`prep 2` 停在部署界面，再用 `pick`、`shelf`、`equip`、`deploy`；花星星解锁配件用 `unlock`，小队学说用 `doctrine`（`doctrine reset` 退点），队员升级用 `upgrade`，`info 名字` 看说明和数值。

进关后全队默认停步射击（看见敌人先站住打完再走）；扔投掷物时人不站门洞、不正对开口：关着的门站在门侧开门扔进去，做不到的写法会被拒并说明怎么扔。运行 `squad.py help` 会列出全部命令和步骤。

写成程序，两个控制者同时指挥：

```python
from squad import Squad

red = Squad("red", [1, 4])       # 1、4 号只听这条连接的，断开自动放手
blue = Squad("blue", [2, 3])     # 另一个进程里开也一样
red.say("1: to 3.1 -7 left\n4: to 3.1 -7 right, kick, flash")
for state in blue.watch():       # 每帧一份
    ...
```

步骤、坐标命令和状态字段见[协议](docs/live.md)。

## 让大模型打

先装好 [llm-desk](../llm-desk/)。游戏要用插件开，不要用 llm-desk 的 `desk.py start`（那样写的是你的原存档）：

```powershell
cd door-kickers-2\live
python game.py start --new --place 0,0,1280,720
cd ..\..\llm-desk
.venv\Scripts\python tools\master.py
```

模型拿到的是和 `squad.py` 同一套命令（进关、下令、观战、看战报），不点鼠标。开场说明在 [prompt.md](prompt.md)。

| 环境变量 | 作用 | 默认 |
|---|---|---|
| `LLM_DESK_HOME` | 存档副本和日志放哪 | `llm-desk\run` |
| `DK2_PORT` | 本机端口 | `47290` |
| `CXX` | `g++` 的路径 | 在 PATH 里找 |

## 限制

- 只用于离线单人任务。它会向游戏进程注入 DLL，不要进在线合作。
- 默认静音、30 帧；`start` 加 `--sound`、`--fps` 可改。
- 在 v1.16（build 27628156）上测过。函数地址按名字从游戏自带的 PDB 查，小更新通常不用改。
- 命令、地图和战报都是英文。
- 副本里的进度不会回到原存档。Steam 成就仍会解锁。

## 其他工具

`dk2agent/` 是更早的实验：把官方地图解析成墙、门、窗和网格的解析器，旧版本的只读任务时钟，以及一组没有训练过的强化学习组件。用法见[开发文档](docs/development.md)。

[协议](docs/live.md) · [开发文档](docs/development.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
