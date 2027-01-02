# 深圳 I/O：大模型自动游玩

让大模型自己玩《深圳 I/O》（SHENZHEN I/O）：读邮件和手册，摆芯片、接线、写汇编、跑测试。整块电路板直接从游戏里读，改板子走游戏自己的处理函数，不用看图认字，也不动鼠标。

| 命令 | 作用 |
|---|---|
| `tasks()` / `task(名字)` | 收到的任务和最好成绩 / 任务说明全文 |
| `board()` / `shop()` | 整块板子：零件、引脚连着谁、程序、报错 / 能用的零件 |
| `put`、`move`、`take`、`turn`、`rom` | 放、挪、拆、翻转零件，给只读存储器填数 |
| `wires('芯片1.x0-无线rx', …)` | 列出要接的线，自动排走法、架桥、画好并核对 |
| `program('芯片1', '…')` | 逐行检查后写入程序 |
| `test()` / `step()` / `wave()` | 跑测试，报哪一拍哪个信号不对 / 单步 / 整段波形 |

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境，设好模型接口。
2. 编译注入件（需要 Visual Studio 2022 的 C++ 生成工具），再转手册（需要 [poppler](https://poppler.freedesktop.org/)）：

   ```powershell
   cd llm-desk
   .venv\Scripts\python ..\shenzhen-io\native\build.py
   .venv\Scripts\python ..\shenzhen-io\tools\manual.py
   ```

## 使用

在 `llm-desk` 目录运行：

```powershell
.venv\Scripts\python tools\desk.py start shenzhen
.venv\Scripts\python tools\master.py
```

## 限制

- 只适用 Steam build 9646624，中文界面。直接接口靠 `native/szlogic.names` 里的内部名字，游戏更新后会对不上。
- 6 个成就全部拿到。最难的几关另用了离线搜索布线的脚本，没有收录；隐藏谜题的入口是玩家提示的。
- 布线器是启发式的，“排不下”不等于无解。
- 先备份“文档”里的 `My Games\SHENZHEN IO`。
- 会解锁 Steam 成就。
- 整理成这一版后编译过，也连着游戏读过任务和整块电路板，没有再完整打一关。

[经验](docs/notes.md)

## 许可

自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
