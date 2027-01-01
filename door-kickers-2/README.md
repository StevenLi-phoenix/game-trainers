# 破门而入 2：自动控制实验

**未完成，不能自动玩游戏。** 能单独使用的有：

- 地图解析器：把官方地图解析成墙、门、窗、部署点和网格。
- 只读任务时钟。
- 一组强化学习组件，只用合成数据测过，没有训练。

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

## 限制

- 时钟只支持 v1.12（build `20072026`）。启动时核对 exe 的 SHA-256，不一致就拒绝读取。
- 时钟会读游戏进程内存，只在单人任务里用，不要进在线合作。
- 开着游戏做试验前，先备份 `%LOCALAPPDATA%\KillHouseGames\DoorKickers2`，并关掉 Steam 云存档。

[开发文档](docs/development.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
