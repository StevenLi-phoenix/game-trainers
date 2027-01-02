# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

## 做到哪一步

| 部分 | 状态 |
|---|---|
| 实时指挥（`live/`） | 可用，v1.16。打赢过第 1、2 关；第 73 关的大空地上，一名狙击手和两名机枪手架枪 20 秒击倒 16 人，最远 58 米，无人阵亡。实测过：走位和逐段朝向、翻越、踢门、撬锁、投掷和抛过矮墙、压制、架枪、换弹和姿态、口令、解绑人质、选人换装备、热更新、两个控制者同时指挥。没有实测：拆弹做完、炸门和安放炸药、燃烧瓶、固定机枪、拘捕、劝说、驱散 |
| 地图解析 | 可用。官方地图包里的地图（v1.12 时 106 个）都能解析成墙、门、窗、部署点和网格；只有第一关和游戏画面做过对照，六个检查点最大误差 1.34 像素 |
| 只读任务时钟 | 可用，但只认一个旧版本（见下）。短测采样 119.99 Hz，正常重开后归零 |
| 可见信息模型 | 只有数据结构和“最后一次看见的位置”逻辑，有单元测试；没有从截图识别对象的程序 |
| 网络、行为克隆、PPO、GAE、奖励、课程 | 有代码，只在合成张量上测过，没有训练 |
| 输入隔离 | 验证了两个 Xvfb 虚拟显示的鼠标互不影响；游戏在 Wine 里停在 Steam 初始化，没有进主菜单 |

还缺：

1. 把 `dk2agent` 的策略接到 `live/` 上。
2. 连续 100 次重开的稳定性测试。
3. 示范数据、训练和评估。

## 使用前：关闭联网上传

只用于离线单人任务。Steam 商店页（2026-12 查询）列出单人、在线合作、成就、统计和 Steam 云。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| Steam 云存档 | 有。单人进度会同步 | 先备份 `%LOCALAPPDATA%\KillHouseGames\DoorKickers2`，再到 Steam：库 → 右键游戏 → 属性 → 通用，关掉云存档 |
| 在线合作 | 游戏菜单里有“在线合作”，可以主持或加入 | 不要进入。`dk2agent.clock` 会读取游戏进程内存，只在单人任务里用 |
| 成就和统计 | 有。选项里只核实到“重置成就”，没有核实到停用开关 | Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 排行榜 | Steam 商店页没有列出。speedrun.com 上的榜单是第三方网站，要自己提交 | 不要提交自动操作得到的成绩 |

`live/` 把存档目录换成副本，原目录不动，所以 Steam 云也不会变；打赢关卡仍会解锁成就。

## 适用版本

- 时钟只支持 Steam build `20072026`（v1.12）的 `DoorKickers2.exe`。启动时核对 SHA-256，不一致就拒绝读取，所以更新后的游戏用不了。换版本要重新找地址，方法见 [docs/notes.md](notes.md)。
- 地图解析最初在同一版本上测试。收录时在 build 27628156 上又跑了一遍，地图包里的 118 个 XML 全部能解析，没有再和画面对照。

## 改插件

改完 `dk2live.cpp` 运行 `python game.py reload`：重新编译并换进正在跑的游戏，这一局和各条连接都不断。用到新的字段写成 `O(名字, "类型.字段")`，新函数加进 `game.py` 的 `FUNCTIONS`，偏移会自动查。`python symbols.py type <类型> [正则]` 列字段。

日志在 `LLM_DESK_HOME` 下的 `door-kickers-2/dk2live.log`，记录每条收到的命令。

## 更早的工具怎么用

需要 Python 3.11 以上。地图、时钟和记录工具只用标准库，在本目录运行。

解析地图，输入是你自己安装的游戏：

```powershell
$data = 'C:\Program Files (x86)\Steam\steamapps\common\DoorKickers2\data'
New-Item -ItemType Directory -Force output | Out-Null
python -m dk2agent.mapparse "$data\maps\data_store.zip" --member pathtosuckless.xml --entities "$data\entities" --cell-m 0.125 --output output/map.json
```

读任务时钟，游戏要在运行：

```powershell
Get-Process DoorKickers2 | Select-Object Id, Path
python -m dk2agent.clock --pid <PID> --seconds 3 --hz 120
```

汇总回合记录，格式见 `examples/episodes.jsonl`：

```powershell
python -m dk2agent examples/episodes.jsonl
```

记录里的 `evidence` 只是文字，程序不检查文件是否存在。示例是编写的，引用的截图没有附带。

输入隔离探针要在 Linux 或 WSL 里运行，需要 `Xvfb` 和 X11、XTest 运行库，并且要放在没有网络、`/tmp` 独立的命名空间里（例如 bubblewrap）：

```bash
bwrap --unshare-user --unshare-net --ro-bind / / --dev /dev --tmpfs /tmp --perms 1777 --dir /tmp/.X11-unix --die-with-parent -- python3 "$PWD/tools/probe_x11_isolation.py"
```

## 测试

```powershell
uv venv --python 3.12
uv pip install --index https://download.pytorch.org/whl/cpu "torch==2.9.1+cpu"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试只用合成数据，不需要游戏。没有验证过 GPU 训练。

## 目录

| 路径 | 内容 |
|---|---|
| `live/dk2live.cpp` | 注入游戏的插件：换存档目录、窗口留在后台、每帧收命令和推状态 |
| `live/symbols.py` | 按名字从 PDB 查函数地址和字段偏移 |
| `live/game.py` | 复制存档、从 Steam 开游戏、装插件 |
| `live/client.py`、`live/squad.py` | 连接；把“到哪扇门、怎么进”翻成坐标命令 |
| `dk2agent/mapparse.py` | 地图 XML 解析和栅格化 |
| `dk2agent/clock.py` | 只读任务时钟 |
| `dk2agent/obs.py`、`raster.py` | 可见信息模型、网络输入图层 |
| `dk2agent/policy.py`、`rollout.py`、`reward.py` | 策略和价值网络、GAE 与循环批次、奖励和课程 |
| `dk2agent/metrics.py`、`__main__.py` | 回合记录校验和汇总 |
| `tools/probe_x11_isolation.py` | 输入隔离探针 |
| `examples/` | 回合记录示例 |
| `docs/notes.md` | 经验 |

依赖只有 PyTorch 2.9.1（策略部分）。没有收录：游戏文件、解析出的地图、截图、采样数据、从 exe 提取的类型名列表。没有模型权重。
