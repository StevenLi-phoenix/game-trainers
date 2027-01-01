# 脑叶公司：控制器和自动打法

用命令行或 MCP 玩《脑叶公司》，不用键鼠，另带自动打法。2026-12-16 在第 9 周目打完第 50 天，进入真结局。

每条玩法命令都走游戏自己的界面处理函数和校验，不改资源、数值或概率，游戏界面看不到的信息不返回。

```
游戏 ── BepInEx 插件 ── TCP 127.0.0.1:47811 ── client/lobotomy_ctl ── lcctl（CLI、自动打法）
                                                                  └── lcctl-mcp（MCP）
```

## 安装

1. 游戏目录安装 BepInEx 5.4.x x64（`winhttp.dll` + `BepInEx/`）。
2. 编译插件（自动复制到 `BepInEx/plugins/LobotomyController/`）：
   ```powershell
   dotnet build mod/LobotomyController -c Release
   ```
   `LobotomyController.csproj` 中的 `GameDir` 指向游戏目录，按需修改，或加 `-p:GameDir="你的游戏目录"`。编译引用的 `Assembly-CSharp.dll`、Unity 和 BepInEx 的 DLL 都从你自己的游戏目录读取，本仓库不附带。
3. 客户端：
   ```powershell
   cd client; uv venv; uv pip install -e .
   ```
4. 设环境变量 `LC_GAME_DIR` 指向游戏目录（默认是 Steam 的 C 盘安装位置）。客户端会往其中的 `BepInEx/config/` 写计划文件。
5. 启动游戏（Steam 正常启动即可）。端口可用环境变量 `LC_CONTROLLER_PORT` 修改。

### 生成数据文件

自动打法和测试要用从游戏导出的数据，本仓库不附带。先装好插件并启动游戏，然后在本目录执行：

```powershell
mkdir docs/wiki
$env:PYTHONUTF8 = 1
client/.venv/Scripts/python -c "import json; from lobotomy_ctl.client import Client; open('docs/wiki/codex.json', 'w', encoding='utf-8').write(json.dumps(Client().call('codex.dump'), ensure_ascii=False))"
python tools/build_wiki.py "你的游戏目录"       # 异想体资料 -> docs/wiki/abnormalities.*
python tools/build_mapgraph.py "你的游戏目录"   # 设施地图 -> docs/wiki/mapgraph.json
```

只用插件、CLI 的单条命令和 MCP 时不需要这一步。

注释里提到的 `plan.md`、`decompiled/`、`enums`、`logs/` 和 `docs/wiki/*.md` 是作者的本地资料，没有公开。注释里的“第 N 周目”指这次通关过程中的第几次从头游玩。

## 命令行

```powershell
lcctl help                         # 列出全部命令和说明
lcctl state                        # 当前阶段 + 该阶段可用操作
lcctl state detail=full
lcctl title.continue
lcctl agent.work agent=1 creature=2 work=W
lcctl agent.suppress agents=[1,2,3] target=5 kind=creature
lcctl wait phase=manage timeout=120
lcctl repl                         # 交互模式
lcctl auto --days 5                       # 连续 5 次 play day（玩家逻辑见 lobotomy_ctl/play）
```

参数写成 `key=value`，value 按 JSON 解析（失败时当字符串）。`--json` 输出原始 JSON。

## 连续打

```powershell
python tools/run_days.py --until 45        # 从当前这天打到第 45 天，没过就停
python tools/new_run.py 11                 # 备份存档，开新周目，打到第 50 天
python tools/practice_day.py --times 4     # 反复练同一天，看稳定性
```

- 每天开打前自动备份存档。日志和备份放在 `run/`，用环境变量 `LC_WORK_DIR` 改位置。
- `time.turbo` 让帧跑得更快，每帧的步长不变，结果和原速逐帧相同。设 `LC_TURBO=0` 用原速。
- `LC_SHOW=1` 是讲解局：原速、不暂停，镜头跟着操作走。
- 同时开几个游戏见 [docs/multi-instance.md](docs/multi-instance.md)。

打完后，`python -m tools.video --help` 能从日志离线生成讲稿、字幕和镜头清单。

## MCP

MCP 客户端配置示例（`.mcp.json`）：

```json
{
  "mcpServers": {
    "lobotomy-corp": {
      "command": "<本目录路径>/client/.venv/Scripts/python.exe",
      "args": ["-m", "lobotomy_ctl.mcp_server"]
    }
  }
}
```

工具：
- 通用：`lc_state`、`lc_commands`、`lc_call(command, args)`、`lc_screenshot`、`lc_ui_buttons`、`lc_ui_click`、`lc_reflect_get`。
- 流程：`lc_title`、`lc_story`、`lc_extract`、`lc_expand`、`lc_result`。
- 部署：`lc_research`、`lc_hire`、`lc_upgrade`、`lc_assign`、`lc_equip`、`lc_core_suppression`、`lc_start_day`。
- 工作日：`lc_time`、`lc_work`、`lc_tool`、`lc_suppress`、`lc_move`、`lc_bullet`、`lc_end_day`。

推荐循环：`lc_state` 看 `phase` 与 `actions` → 调对应工具 → 再看 `lc_state`。

## 限制

- 适用 1.0.2.13f1。通关用的是 CLI 的 `play day`，没有用 MCP 打完过一整天。
- 插件只监听 `127.0.0.1`，没有鉴权：本机任何程序都能向它发命令。
- 游戏是否上传统计数据没有核实，稳妥起见用 Steam 菜单里的“转至离线”。

[开发文档](docs/development.md) · [游戏内部接口](docs/game-api.md) · [经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 依赖 [BepInEx](https://github.com/BepInEx/BepInEx)（LGPL-2.1），由使用者自己安装。
