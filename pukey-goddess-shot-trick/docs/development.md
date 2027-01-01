# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

## 使用前：关闭联网上传

只用于离线单机。Steam 商店页（2026-12 查询）列出单人、成就和 Steam 云，没有列出联机和排行榜。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| Steam 云存档 | 有。操作产生的进度会同步并覆盖云端存档 | 先备份存档，再到 Steam：库 → 右键游戏 → 属性 → 通用，关掉云存档 |
| 成就 | 有，经游戏的成就模块写到 Steam。控制器打出来的进度也会解锁 | 没有核实到游戏内的开关。Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 联机、排行榜 | 商店页没有列出；导出的类里也没找到排行榜 | 不用处理 |

`tools/launch.ps1` 经 Steam 启动游戏，所以先设好上面两项再运行。

## 生成规则数据

`pk_rule` 查的酒、酒诡、灵魂、关卡数值表来自游戏资源，仓库不附带。没有这份数据时 `pk_rule` 会提示去生成，其余功能不受影响。

需要 .NET 10 SDK。在本目录执行：

1. 导出反射信息。游戏运行时执行：

   ```powershell
   python tools/install.py --admin on
   python client/pukey_ctl/cli.py dump.usmap
   python client/pukey_ctl/cli.py dump.jmap
   python tools/install.py --admin off
   ```

   产物在游戏的 `Binaries/Win64/ue4ss/`。移到 `decompiled/dump/`，改名为 `mappings.usmap` 和 `game.jmap`。

2. 解包并生成表格：

   ```powershell
   dotnet run -c Release --project tools/Decompile -- "<游戏目录>\PUKEY_GODDESS_SHOT_TRICK\Content\Paks" decompiled/dump/mappings.usmap decompiled/content
   python tools/build_wiki.py
   ```

结果在 `docs/wiki/`。它和 `decompiled/` 都含游戏内容，已被 git 忽略，不要公开。

想继续研究游戏逻辑，还有 `jmap_headers.py`（导出类和函数声明）、`script_dump.py`（剧本和分支条件）、`condense.py`（压缩蓝图伪代码）、`native_dis.py`（反汇编原生函数）。用法写在各文件开头，做法见 [docs/notes.md](notes.md)。

## 目录

| 路径 | 内容 |
|---|---|
| `mod/PukeyBridge/Scripts/` | 游戏内 Lua 桥：`main` 引导和通信，`app` 分派，`game` 局面与决策点，`commands` 命令，`search`、`nav` 探索走位，`ui`、`lib`、`json`、`trace` |
| `client/pukey_ctl/` | 客户端、CLI、MCP、文本视图、规则查询、自动打法、模拟器 |
| `client/tests/` | 离线测试 |
| `tools/` | 安装、启动、截图、解包和分析 |
| `docs/` | [规则与策略](game-rules.md)（含结局剧透）、[经验](notes.md) |

## 验证范围

- 适用版本：游戏 1.0.2（build 27430232，UE 5.8.4）。更新后偏移和界面可能变化，需要重新核对。
- 实机跑通过：启动、新游戏、第一关三胜并拿到钥匙、进入第二关、一次结局和重开。自动打法最远到第二关。
- 没有通关过。第三关以后、挑战模式和多数结局只有静态分析。
- 收录时改了默认路径、缺文件提示和几处说明，只跑过离线测试，没有再进游戏验证。

```powershell
python client/tests/test_logic.py
uv run --with luaparser python tools/luacheck.py
```
