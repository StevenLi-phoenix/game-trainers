# Mindustry：大模型自动游玩

让大模型自己玩《Mindustry》的战役。除了看图点击，它还能直接读到局势，并按格子坐标操作：

- 波次、核心血量、库存、敌人和当前任务。
- 当前视野的建筑清单和色块地图。
- 检查断头的传送带、缺料的工厂、没弹药的炮塔。
- 科技树、核心数据库，只给已解锁的内容。

读到的都是游戏画面上能看到的，不改数值。

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境并编译注入件。
2. 从自己的游戏导出科技树和数据库，在本目录运行，游戏更新后要重跑：

   ```powershell
   ..\llm-desk\.venv\Scripts\python tools\dump.py
   ```

## 使用

在 `llm-desk` 目录运行：

```powershell
.venv\Scripts\python tools\desk.py start mindustry
.venv\Scripts\python tools\master.py
```

## 限制

- 适用 Steam build 27583494。
- 战役没有打完：停下时 87 个成就解锁了 2 个。
- 只在单机战役里用，不要进多人游戏。会解锁 Steam 成就。
- 开打前先备份游戏目录里的 `saves`。
- 整理成这一版后，导出脚本跑通过，没有再连着游戏玩过。

[经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。Mindustry 本身是 GPL-3.0，这里不含它的代码和数据。
