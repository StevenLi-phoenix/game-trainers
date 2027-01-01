# 《酒鬼女神的酒诡》控制器

用命令行或 MCP 玩《酒鬼女神的酒诡》（PUKEY GODDESS SHOT TRICK，Steam appid 4150720），不用键鼠：看局面、选瓶、用酒诡、选杯、探索、对话都是一条命令，动画和台词自动推进。另带一个自动打法、一个胜率模拟器和一套从游戏资源生成规则表的工具。

它不是修改器：不改数值，动作走游戏自己的按钮和输入，没翻开的杯子只返回“未知”。游戏内的部分是 [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) 的 Lua mod。

## 使用前：关闭联网上传

只用于离线单机。Steam 商店页（2026-12 查询）列出单人、成就和 Steam 云，没有列出联机和排行榜。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| Steam 云存档 | 有。操作产生的进度会同步并覆盖云端存档 | 先备份存档，再到 Steam：库 → 右键游戏 → 属性 → 通用，关掉云存档 |
| 成就 | 有，经游戏的成就模块写到 Steam。控制器打出来的进度也会解锁 | 没有核实到游戏内的开关。Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 联机、排行榜 | 商店页没有列出；导出的类里也没找到排行榜 | 不用处理 |

`tools/launch.ps1` 经 Steam 启动游戏，所以先设好上面两项再运行。

## 安装

需要 Windows、Steam 版游戏、Python 3.10 以上。

```powershell
$env:PUKEY_GAME_DIR = 'C:\Program Files (x86)\Steam\steamapps\common\PUKEY_GODDESS_SHOT_TRICK'
python tools/install.py
powershell -NoProfile -ExecutionPolicy Bypass -File tools/launch.ps1
python client/pukey_ctl/cli.py boot
```

上面的目录就是默认值，游戏装在别处才需要设环境变量。

`install.py` 从 UE4SS 官方 Release 下载 v4.0.0，核对 SHA-256 后解压到游戏的 `Binaries/Win64`，只启用本项目的桥，自带的控制台和作弊 mod 都不装。其他用法：

| 命令 | 作用 |
|---|---|
| `install.py --mod-only` | 只更新 Lua，游戏运行时可用；之后执行 `cli.py mod.reload` |
| `install.py --admin on` / `off` | 开关调试命令（执行任意 Lua、导出反射信息），默认关 |
| `install.py --remove` | 从游戏目录删除 `dwmapi.dll` 和整个 `ue4ss`。自己另装过 UE4SS 的话也会一起删掉 |

## 使用

看输出里“等待”一节写的命令，用 `do` 执行，输出就是下一个决策点和途中的台词。

```powershell
python client/pukey_ctl/cli.py do title.new
python client/pukey_ctl/cli.py do title.difficulty difficulty=normal
python client/pukey_ctl/cli.py do bottle.accept
python client/pukey_ctl/cli.py do trick.use index=1
python client/pukey_ctl/cli.py do glass.pick index=2
python client/pukey_ctl/cli.py do search.interact spot=Armor
python client/pukey_ctl/cli.py state
python client/pukey_ctl/cli.py help
python client/pukey_ctl/cli.py speed x=3
python client/pukey_ctl/cli.py trace n=40
python client/pukey_ctl/cli.py shot
```

- 已有存档时，`title.new` 要加 `overwrite=true`，会覆盖原进度。继续旧进度用 `title.continue`。
- `speed` 只加快演出，范围 1–4 倍，不影响判定。
- 同一时间只运行一个客户端，两个会互相抢点击。

### MCP

```powershell
cd client
uv venv
uv pip install -e .
```

```json
{
  "mcpServers": {
    "pukey": {
      "command": "uv",
      "args": ["run", "--directory", "<本目录>/client", "pukey-mcp"]
    }
  }
}
```

工具：`pk_start` `pk_state` `pk_act` `pk_advance` `pk_rule` `pk_commands` `pk_call` `pk_trace` `pk_screenshot`。

### 自动打法和模拟器

```powershell
cd client
python -m pukey_ctl.autoplay --steps 60
python -m pukey_ctl.sim
python -m pukey_ctl.sim --fam 18 --max 20
```

策略在 `autoplay.py` 的 `decide()`。模拟器不需要游戏，用同一套策略估算各关胜率，改策略后先看它。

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

想继续研究游戏逻辑，还有 `jmap_headers.py`（导出类和函数声明）、`script_dump.py`（剧本和分支条件）、`condense.py`（压缩蓝图伪代码）、`native_dis.py`（反汇编原生函数）。用法写在各文件开头，做法见 [docs/notes.md](docs/notes.md)。

## 目录

| 路径 | 内容 |
|---|---|
| `mod/PukeyBridge/Scripts/` | 游戏内 Lua 桥：`main` 引导和通信，`app` 分派，`game` 局面与决策点，`commands` 命令，`search`、`nav` 探索走位，`ui`、`lib`、`json`、`trace` |
| `client/pukey_ctl/` | 客户端、CLI、MCP、文本视图、规则查询、自动打法、模拟器 |
| `client/tests/` | 离线测试 |
| `tools/` | 安装、启动、截图、解包和分析 |
| `docs/` | [规则与策略](docs/game-rules.md)（含结局剧透）、[经验](docs/notes.md) |

## 验证范围

- 适用版本：游戏 1.0.2（build 27430232，UE 5.8.4）。更新后偏移和界面可能变化，需要重新核对。
- 实机跑通过：启动、新游戏、第一关三胜并拿到钥匙、进入第二关、一次结局和重开。自动打法最远到第二关。
- 没有通关过。第三关以后、挑战模式和多数结局只有静态分析。
- 收录时改了默认路径、缺文件提示和几处说明，只跑过离线测试，没有再进游戏验证。

```powershell
python client/tests/test_logic.py
uv run --with luaparser python tools/luacheck.py
```

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) v4.0.0，MIT，安装时从官方下载。
- [CUE4Parse](https://github.com/FabianFG/CUE4Parse)，Apache-2.0，由 NuGet 获取。
- [mcp](https://github.com/modelcontextprotocol/python-sdk)；分析工具另用 capstone、pefile、luaparser。

没有收录：解包资源、反编译代码、数值表、剧本原文、存档、日志和截图。
