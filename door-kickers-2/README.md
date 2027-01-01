# 《破门而入 2》自动控制实验（未完成）

**这个项目没有完成，不能自动玩游戏。** 没有向游戏发命令的部分，没有训练过的模型，也没有一次正式评估。

目标是训练一个只看屏幕上可见信息、全程 1 倍速、零受伤通关的单人任务策略（Door Kickers 2: Task Force North，Steam appid 1239080）。现在能单独使用的是地图解析器、只读任务时钟，以及一组只用合成数据测过的强化学习组件。

## 做到哪一步

| 部分 | 状态 |
|---|---|
| 地图解析 | 可用。官方地图包里的地图（v1.12 时 106 个）都能解析成墙、门、窗、部署点和网格；只有第一关和游戏画面做过对照，六个检查点最大误差 1.34 像素 |
| 只读任务时钟 | 可用，但只认一个旧版本（见下）。短测采样 119.99 Hz，正常重开后归零 |
| 可见信息模型 | 只有数据结构和“最后一次看见的位置”逻辑，有单元测试；没有从截图识别对象的程序 |
| 网络、行为克隆、PPO、GAE、奖励、课程 | 有代码，只在合成张量上测过，没有训练 |
| 输入隔离 | 验证了两个 Xvfb 虚拟显示的鼠标互不影响；游戏在 Wine 里停在 Steam 初始化，没有进主菜单 |

还缺：

1. 向指定游戏实例发命令并确认生效的通道。没有它，脚本策略和训练都做不了。
2. 从画面识别队员、敌人、视野和全队生命值。
3. 从采集画面到命令生效的延迟测量，以及连续 100 次重开的稳定性测试。
4. 示范数据、训练和评估。一次人工操作试跑在 120 秒时限内没有完成关卡，不算评估。

## 使用前：关闭联网上传

只用于离线单人任务。Steam 商店页（2026-12 查询）列出单人、在线合作、成就、统计和 Steam 云。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| Steam 云存档 | 有。单人进度会同步 | 先备份 `%LOCALAPPDATA%\KillHouseGames\DoorKickers2`，再到 Steam：库 → 右键游戏 → 属性 → 通用，关掉云存档 |
| 在线合作 | 游戏菜单里有“在线合作”，可以主持或加入 | 不要进入。`dk2agent.clock` 会读取游戏进程内存，只在单人任务里用 |
| 成就和统计 | 有。选项里只核实到“重置成就”，没有核实到停用开关 | Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 排行榜 | Steam 商店页没有列出。speedrun.com 上的榜单是第三方网站，要自己提交 | 不要提交自动操作得到的成绩 |

现有代码不写游戏内存、不改存档、不向游戏发送输入，因此本身不会解锁成就。上面的设置是为开着游戏做试验准备的。

## 使用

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

## 适用版本

- 时钟只支持 Steam build `20072026`（v1.12）的 `DoorKickers2.exe`。启动时核对 SHA-256，不一致就拒绝读取，所以更新后的游戏用不了。换版本要重新找地址，方法见 [docs/notes.md](docs/notes.md)。
- 地图解析最初在同一版本上测试。收录时在 build 27628156 上又跑了一遍，地图包里的 118 个 XML 全部能解析，没有再和画面对照。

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
| `dk2agent/mapparse.py` | 地图 XML 解析和栅格化 |
| `dk2agent/clock.py` | 只读任务时钟 |
| `dk2agent/obs.py`、`raster.py` | 可见信息模型、网络输入图层 |
| `dk2agent/policy.py`、`rollout.py`、`reward.py` | 策略和价值网络、GAE 与循环批次、奖励和课程 |
| `dk2agent/metrics.py`、`__main__.py` | 回合记录校验和汇总 |
| `tools/probe_x11_isolation.py` | 输入隔离探针 |
| `examples/` | 回合记录示例 |
| `docs/notes.md` | 经验 |

依赖只有 PyTorch 2.9.1（策略部分）。没有收录：游戏文件、解析出的地图、截图、采样数据、从 exe 提取的类型名列表。没有模型权重。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
