# 苏丹的游戏：大模型自动游玩

让大模型自己玩《苏丹的游戏》。界面上的文字、手牌、地图事件和按钮都直接从游戏里读，不靠截图认字；点击和放牌走游戏自己的处理函数，不动鼠标。

| 命令 | 作用 |
|---|---|
| `look()` | 当前界面：回合、手牌、事件、槽位、结算文字、能点的东西 |
| `tap(编号或文字)` | 打开事件、点按钮、看牌的详情 |
| `put_card(牌名, 槽)` | 把牌放进槽位，并报告结果 |
| `read_on()` | 一直翻完剧情和结算，要掷骰或选择时停下 |
| `hand()` | 手里的牌和坐标 |

## 安装

按 [llm-desk](../llm-desk/) 的说明装好 Python 环境并编译注入件。

## 使用

在 `llm-desk` 目录运行：

```powershell
.venv\Scripts\python tools\desk.py start sultan
.venv\Scripts\python tools\master.py
```

## 限制

- 适用 Steam build 25901963，中文界面。
- 没有打出结局：停下时 15 个成就解锁了 1 个。
- 模型会新开一局。先备份 `%USERPROFILE%\AppData\LocalLow\DoubleCross\SultansGame\SAVEDATA`。
- 会解锁 Steam 成就。
- 整理成这一版后，没有再连着游戏跑过。

[经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
