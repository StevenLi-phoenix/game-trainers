# Transport Fever 2 / 3（狂飙运输）控制器

用命令行或 MCP 操控 Transport Fever 2 和 Transport Fever 3：开局、看数据、选线、建站修路、买车、推进时间，全程不用键鼠。两代共用一套游戏内 Lua 桥、一套命令、一个 CLI 和一个 MCP 服务器。

它不是修改器：建造和买车都走游戏自己的命令与校验，费用由游戏扣，没有改钱、改产量的命令。边界见 [docs/integrity.md](docs/integrity.md)。

## 使用前：关闭联网上传

只用于离线单机。Steam 商店页显示两代都只有单人模式（2026-12 查询），没有列出联机、排行榜和 Steam 云。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| 成就 | 两代都有 Steam 成就，自动操作的对局也可能解锁 | 游戏里没有核实到单独的成就开关。Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 成就（TF2） | 桥从启动参数加载，不算 mod，不会让游戏停发成就 | 游戏配置 `earnAchievementsWithMods` 默认为 false，对局里启用任意 mod 就不发成就。先在菜单里勾选一个 mod，再用 `session.new mods=true` 开局；不加 `mods=true` 会先停用全部 mod |
| 成就（TF3） | 桥装成 mod，但不需要在存档里启用，因此大概率不影响成就（没有实测） | 官方 mod 文档说只启用外观类 mod 时仍发成就。`mod.json` 里的 `cosmetic` 已设为 `false` |
| 云存档 | 商店页没有列出 Steam 云。存档在 Steam 的 `userdata/<账号>/<appid>/local/save` | 不放心可以查看：库 → 右键游戏 → 属性 → 通用；有云存档开关就关掉 |
| Mod 上传 | 工具不会上传任何 mod | 不要把 `tfctl_bridge` 发布到创意工坊或 Mod Hub |

使用前自己备份存档目录。

## 功能与验证范围

| | TF2 | TF3 |
|---|---|---|
| 启动、开局、存档、读档、退出 | 实机通过 | 实机通过 |
| 公路货运整条线：选址、修路、车库、买车、收入入账 | 实机通过 | 实机通过；连接路成功修过一条 |
| 公路客运 | 有命令，没有实机验证 | 能建线；1900 年小地图上一年只有零星乘客 |
| 贷款 | 没有专门命令，用 `ui.*` 点界面 | `loans`、`loan.take`、`loan.repay` 实机通过 |
| 铁路、水运、空运 | 只能看数据，不能建 | 只能看数据，不能建 |
| 战役 | 建造和购买由程序拒绝 | 同左 |

测试版本：TF2 build 35924，TF3 build 40464。没有用它打完过一整局。收录时改过 `mod.json` 的 `cosmetic`、数据缺失时的提示和生成脚本，这些改动只做过离线测试，没有再进游戏验证。

## 安装

需要 Windows、Steam 版游戏、Python 3.11 以上。CLI 只用标准库；MCP 要装依赖：

```powershell
cd client
uv venv
uv pip install -e .
```

必须用 `-e` 安装：程序按源码位置寻找 `bridge/` 和 `docs/`。

游戏目录从 Steam 的注册表项和库列表自动查找。找不到时设环境变量：

| 变量 | 含义 |
|---|---|
| `TFCTL_STEAM` | Steam 安装目录，如 `C:\Program Files (x86)\Steam` |
| `TFCTL_USERDATA_TF2`、`TFCTL_USERDATA_TF3` | 该游戏的 `userdata/<账号>/<appid>/local` 目录；不设时取最近用过的账号 |
| `TFCTL_GAME` | 默认操作哪一代，`tf2` 或 `tf3` |

### 生成配方数据

`plan` 和 `route` 要用工业配方和估价系数。配方来自游戏文件，仓库不附带，从自己的游戏生成：

```powershell
python tools/build_gamedata.py tf2

python tools/extract_scripts.py tf3
uv run --with lupa python tools/build_gamedata.py tf3
```

结果写到 `client/tfctl/data/<game>.json`，抽出的脚本在 `decompiled/`，两处都已被 git 忽略。TF3 约抽出 55 MB 文本。

没有这份数据时：`plan` 和 `route` 会报“缺少配方数据”，并提示要运行的命令；MCP 的 `tf_rule` 仍能查规则文档，只是没有配方；其余命令照常可用。生成后用英文货名（如 `STEEL`）查配方。

## 使用

```powershell
cd client
python -m tfctl.cli tf2 start
python -m tfctl.cli tf2 session.new size=1 ratio=0 year=1900 difficulty=0 seed=abc
python -m tfctl.cli tf2 plan n=8
python -m tfctl.cli tf2 route from=<产地id> to=<目的地id>
python -m tfctl.cli tf2 line.problems
python -m tfctl.cli tf2 advance days=180
python -m tfctl.cli tf2 state
python -m tfctl.cli tf2 session.save name=main
python -m tfctl.cli tf2 stop
```

- 把 `tf2` 换成 `tf3` 就是另一代。两代的 `session.new` 参数不同，用 `help` 看说明。
- `python -m tfctl.cli tf2 help` 列出桥的全部命令（游戏要在运行）；不带参数运行，看客户端自己的命令。
- 客运线：`route from=<城市> to=<城市> cargo=PASSENGERS`。
- `stop` 不存盘，先 `session.save`。
- `lua` 调试命令能执行任意代码，默认关闭；`admin on` 才开，用完执行 `admin off`。

### MCP

标准输入输出方式，入口是 `client` 环境里的 `tfctl-mcp`。客户端配置示例：

```json
{
  "mcpServers": {
    "transport-fever": {
      "command": "uv",
      "args": ["run", "--directory", "<本目录>/client", "tfctl-mcp"]
    }
  }
}
```

工具：`tf_start` `tf_state` `tf_plan` `tf_route` `tf_advance` `tf_call` `tf_commands` `tf_rule` `tf_trace` `tf_screenshot` `tf_stop`，都带 `game` 参数。

## 对游戏环境的影响

- 不注入进程，不改游戏安装目录，不往存档里加 mod。TF3 会在用户 mod 目录放一个 `tfctl_bridge`，不用时手动删掉。
- 启动时给 `settings.lua` 和 `profile.lua` 留一份，`stop` 之后还原，菜单里的 mod 勾选、地图大小和“继续”指向都不变。直接结束进程的话，下次 `start` 会先还原。
- TF2 会把带点号的 mod 参数名写成非法 Lua，下次启动弹“加载设置文件时发生错误”并丢设置。启动工具发现时只补引号，原文件留在旁边的 `.settings.lua.bak.*`。
- 存档名强制加 `tfctl_` 前缀，不会覆盖你自己的存档。

## 目录

| 路径 | 内容 |
|---|---|
| `bridge/` | 游戏内的 Lua。`boot` 引导和通信；`compat` 两代差异；`world` 数据；`net`、`road` 路网与修路；`build` 建站；`lines` 线路车辆；`session` 会话；`ui2` TF2 界面；`tf3` TF3 专用；`tf3_mod/` TF3 的 mod 外壳 |
| `client/tfctl/` | Python 客户端：通信、启动退出、规划、CLI、MCP、规则查询 |
| `client/tests/` | 离线测试 |
| `tools/` | 抽取脚本、生成配方、截图 |
| `docs/` | [经验](docs/notes.md)、[边界](docs/integrity.md)、[TF2 规则](docs/rules-tf2.md)、[TF3 规则](docs/rules-tf3.md) |

运行时另外生成 `ipc/`（TF2 信箱、设置快照）和 `logs/`（命令记录、截图）。

## 测试

不需要游戏：

```powershell
python client/tests/test_logic.py
uv run --with lupa python client/tests/test_bridge.py
```

前者检查设置修复、信箱编码和线路规划，后者用 Lua 5.2 编译全部桥模块并跑一遍收发。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
- [mcp](https://github.com/modelcontextprotocol/python-sdk)：MCP 服务器。
- [lupa](https://github.com/scoder/lupa)：只在生成 TF3 数据和跑桥测试时用。

没有收录：游戏脚本、配方数据表、存档、日志和截图。
