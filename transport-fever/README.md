# 狂飙运输 2 / 3：控制器

用命令行或 MCP 操控 Transport Fever 2 和 3：开局、看数据、选线、建站修路、买车、推进时间，不用键鼠。两代共用一套命令。

| 游戏 | Steam ID | 代号 | 测试版本 | 支持程度 |
|---|---|---|---|---|
| Transport Fever 2 | 1066780 | `tf2` | build 35924 | 公路货运实机跑通；贷款用 `ui.*` 点界面 |
| Transport Fever 3 | 3493540 | `tf3` | build 40464 | 公路货运实机跑通；客运能建线；贷款有专门命令 |

建造和买车都走游戏自己的命令与校验，费用由游戏扣，没有改钱、改产量的命令。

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

## 限制

- 两代的铁路、水运、空运只能看数据，不能建。战役里不能建造和购买。
- 自动操作的对局也可能解锁成就。
- 不要把 `tfctl_bridge` 发布到创意工坊或 Mod Hub。

[开发文档](docs/development.md) · [边界](docs/integrity.md) · [经验](docs/notes.md) · 规则：[TF2](docs/rules-tf2.md)、[TF3](docs/rules-tf3.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- [mcp](https://github.com/modelcontextprotocol/python-sdk)：MCP 服务器。
- [lupa](https://github.com/scoder/lupa)：只在生成 TF3 数据和跑桥测试时用。
