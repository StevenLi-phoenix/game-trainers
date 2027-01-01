# 图灵完备：Verilog 转电路，大模型自动游玩

把 Verilog 自动变成《图灵完备》里的电路：选元件、摆放、布线，写进关卡方案并当场载入，不用手工接线。还能直接写入汇编程序和指令集、运行测试、读出报错原文。

配上 [llm-desk](../llm-desk/)，大模型可以自己玩。它用这套工具拿到了全部 10 个成就。

## 安装

1. 按 [llm-desk](../llm-desk/) 的说明装好 Python 环境并编译注入件。
2. 装综合工具：`..\llm-desk\.venv\Scripts\pip install -r requirements.txt`

## 让模型玩

在 `llm-desk` 目录运行：

```powershell
.venv\Scripts\python tools\desk.py start turing
.venv\Scripts\python tools\master.py
```

## 自己用 Verilog 搭电路

先用上面第一条命令打开游戏，再在本目录建一个工作目录：

```powershell
$env:LLM_DESK_TOOLS = (Resolve-Path ..\llm-desk\tools)
mkdir work; cd work
copy ..\..\llm-desk\tools\game.py .
Set-Content -NoNewline game.txt turing
$py = "..\..\llm-desk\.venv\Scripts\python.exe"
& $py game.py verilog levels              # 开放、还没过的关
& $py game.py verilog go <关卡>           # 进这一关
& $py game.py verilog ports               # 模块头、说明和真值表
& $py game.py verilog build <关卡> my.v   # 生成电路并载入
& $py game.py verilog test                # 运行测试
```

- 模块名必须是 `top`，端口照 `ports` 抄。
- 普通 Verilog 会自动换成已解锁的元件，也可以直接点名：`TC_NAND`、`TC_ADD`、`TC_MUX` 等，见 [prompt.md](prompt.md)。
- `verilog score` 看各关成绩，`program` 写汇编或字节，`isa` 写指令集。
- 沙盒用 `verilog go 沙盒`。存储器、屏幕和按钮在源码开头用 `//@` 声明，`verilog ports sandbox` 有写法。
- 覆盖方案前会备份到 `llm-desk\run\turing\verilog-backup`。

## 限制

- **只适配 2.1.349（build 27810824）。** 当场载入靠固定地址，版本对不上就拒绝装入。
- 会改写存档里的关卡方案，并解锁 Steam 成就。用之前先备份存档。
- 仓库不含任何关卡答案。
- 整理成这一版后，没有再连着游戏跑过。

[经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 存档格式和元件引脚位置参考了 [Cong0707/turing-complete](https://github.com/Cong0707/turing-complete)（MIT）。
- [YoWASP Yosys](https://github.com/YoWASP/yosys)（ISC），用 pip 安装。
