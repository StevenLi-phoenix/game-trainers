# 酒鬼女神的酒诡：控制器

用命令行或 MCP 玩《酒鬼女神的酒诡》，不用键鼠：看局面、选瓶、用酒诡、选杯、探索、对话都是一条命令，动画和台词自动推进。另带自动打法和胜率模拟器。

不改数值，动作走游戏自己的按钮和输入，没翻开的杯子只返回“未知”。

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

## 限制

- 适用 1.0.2（build 27430232）。自动打法最远到第二关，没有通关过。
- 先备份存档并关掉 Steam 云存档，否则进度会覆盖云端。打出来的进度也会解锁成就。
- `pk_rule` 要用的数值表需从自己的游戏生成，步骤见[开发文档](docs/development.md)。其余功能不受影响。

[开发文档](docs/development.md) · [规则与策略](docs/game-rules.md)（含结局剧透） · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- [UE4SS](https://github.com/UE4SS-RE/RE-UE4SS) v4.0.0，MIT，安装时从官方下载。
- [CUE4Parse](https://github.com/FabianFG/CUE4Parse)，Apache-2.0，由 NuGet 获取。
- [mcp](https://github.com/modelcontextprotocol/python-sdk)；分析工具另用 capstone、pefile、luaparser。
