# Balatro：goldbot

在金注（最高难度）下玩 Balatro 的规则 bot。同一套策略既能在 [jackdaw](https://github.com/TylerFlar/jackdaw-balatro) 模拟器里跑，也能操作真实游戏。它直接连游戏内 Mod 的命名管道，**不是 MCP**。

作者另有一个 Balatro 项目 [laya-balatro](https://github.com/StevenLi-phoenix/laya-balatro)，那是用决策模型玩的完整版，代码不在这里重复收录。

goldbot 没有赢下金注：真实游戏 79 局全负，模拟器里约 200 局赢 1 局。价值在于桥接、状态转换和“先算准再决策”的做法。

| 路径 | 内容 |
|---|---|
| `goldbot/` | 策略、计分、模拟和实机运行。用法与结果见 [goldbot/README.md](goldbot/README.md) |
| `goldbot/mod/turbo/` | 加速 Mod（Steamodded），F6 开关 |
| `goldbot/mod/balatro-agent-engine-state.patch` | 给 balatro-agent 增加引擎状态输出的补丁 |
| `laya_player/bridge.py` | 命名管道 JSON-RPC 客户端，取自作者的 [laya-balatro](https://github.com/StevenLi-phoenix/laya-balatro)（MIT） |

经验见 [docs/notes.md](docs/notes.md)。

## 使用前：关闭联网上传

游戏是单机的，有 Steam 成就和 Steam 云存档。

- **Steam 云**：Steam 库 → 右键游戏 → 属性 → 通用，关掉云存档，并用一个单独的游戏档案跑 bot。
- **成就**：Steamodded 默认停用成就，不要另装恢复成就的 Mod。
- 用 Steam 菜单里的“转至离线”运行。

## 依赖

- 你自己的 Balatro，加 Steamodded、Lovely 和 [balatro-agent](https://github.com/Arcadi4/balatro-agent) v0.2.6（MIT，作者 4rcadia）。
- 先打 laya-balatro 里的 `mod/balatro-agent.patch`，再打本目录的 `balatro-agent-engine-state.patch`。
- Python 3.12 和 jackdaw（MIT）`e66de78`，安装命令见 goldbot 的 README，在本目录执行。

`--llm deepseek` 是可选项，会调用按量计费的 API；默认只用规则。`hand: "search"` 配置还需要 laya-balatro 里的 `laya_player/search.py`。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，以下除外。
- `laya_player/`：取自 [laya-balatro](https://github.com/StevenLi-phoenix/laya-balatro)（MIT），许可在同目录。
- `goldbot/mod/balatro-agent-engine-state.patch`：对 [balatro-agent](https://github.com/Arcadi4/balatro-agent)（MIT，4rcadia）的修改，原许可在同目录。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 Claude Opus 5.5 编写。整理和经验文档：Claude Opus 5.6。
