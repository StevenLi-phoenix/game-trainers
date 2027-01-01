# 同时开几个游戏

一台机器可以并行打几局、录几路。副本和主游戏互不影响：目录、程序名、存档夹、端口、工作目录全部分开。

## 建一个副本（以 C 为例）

1. 复制整个游戏目录，把 `LobotomyCorp.exe` 和 `LobotomyCorp_Data` 改名为 `LobotomyCorC.exe`、`LobotomyCorC_Data`。
2. Unity 按产品名决定存档夹。把 `LobotomyCorC_Data/globalgamemanagers` 偏移 4152 处的 `Lobotomy` 改成等长的 `LobotomC`，存档就写到 `Project_Moon\LobotomC`。
3. 语言和音量存在存档夹**外面**的 `Project_Moon\LobotomC170808state.dat`。从主游戏的 `Lobotomy170808state.dat` 复制，否则是韩文。
4. 用环境变量指向副本，`tools/` 下的脚本和客户端都认：

| 变量 | 例 |
|---|---|
| `LC_GAME_DIR` | 副本目录 |
| `LC_GAME_NAME` | `LobotomyCorC` |
| `LC_SAVE_NAME` | `LobotomC` |
| `LC_CONTROLLER_PORT` | `47813`（每个副本不同） |
| `LC_WORK_DIR` | 这一局的日志、状态、存档备份目录 |

## 占用

- 每个副本约 2.2 GB 可提交内存，第 46 天以后约 3 GB。五个同开（两局加速、三路录像）时 CPU 约 67%，显存 7.3 GB。
- 可提交内存低于 6 GB 时先停一个。

## 暂停和接着打

在 `LC_WORK_DIR` 里建一个 `pause` 文件，`run_days.py` 打完当天停在下一天的部署阶段。

`new_run.py --real-from` 会把 `run_days.py` 按两段依次启动，第一段因 `pause` 停下后，它会接着启动原速的第二段。要真正停下，连 `new_run.py` 和它的子进程一起结束；接着打时直接用 `run_days.py --until <天>`，并设好 `LC_RUN`。
