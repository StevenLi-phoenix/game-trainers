# Lobotomy Corporation 无键鼠操控器（MCP + CLI）

通过 BepInEx 插件把游戏的全部玩法操作暴露为 TCP JSON 命令，再由 Python 客户端提供 CLI、MCP 服务端和自动驾驶。
全程不需要键盘鼠标，也**不作弊**：每条玩法命令都走游戏自己的 UI 处理函数和校验（与鼠标点击等价），
不直接改资源、数值或概率；概率等信息只返回游戏 UI 本身会显示的内容（未观察的工作成功率返回 `null`）。

**已通关**：2026-12-16，第 9 周目打完第 50 天，进入真结局制作名单（复盘见 [docs/notes.md](docs/notes.md)）。通关用的是 CLI 的 `play day`；MCP 只验证了能连上、能读状态，没有用它打完过一整天。

```
游戏(Unity/Mono) ── BepInEx 插件 LobotomyController ── TCP 127.0.0.1:47811 (JSON 行协议)
                                                            │
                                      client/lobotomy_ctl ──┼── lcctl        CLI / REPL
                                                            ├── lcctl-mcp    MCP 服务端 (stdio)
                                                            └── lcctl auto   自动驾驶
```

## 目录

| 路径 | 内容 |
|---|---|
| `mod/LobotomyController/` | BepInEx 插件（net35），命令实现 |
| `client/` | Python 包 `lobotomy_ctl`：客户端、CLI、MCP、自动驾驶 |
| `docs/game-api.md` | 游戏内部接口、插件约束、`play` 命令和 trace 的说明 |
| `docs/notes.md` | 经验与复盘 |
| `tools/` | 从自己的游戏生成数据的脚本；`restart_game.ps1` 重启游戏并等待插件就绪 |

## 使用前：关闭联网上传

Steam 商店页列出的功能只有单人和家庭共享，没有联机、排行榜、成就或 Steam 云（2026-12 查询）。游戏自身是否上传统计数据没有核实，稳妥起见用 Steam 菜单里的“转至离线”。

插件只监听本机 `127.0.0.1`，没有鉴权：运行期间，本机上的任何程序都能向它发命令。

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

### 测试

`client/tests/test_*.py` 可以逐个用 Python 运行，不连游戏，但需要上面生成的 `codex.json` 和 `mapgraph.json`。没有这些文件时只有 `test_trace.py` 能通过。

## CLI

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

## 阶段（`phase`）

`intro` → `title` → `story.extract` / `story.dialogue` / `story.choice` / `story.*popup` / `story.expand` → `loading`
→ `prepare`（`prepare.research` 等子阶段）→ `manage` → `result` → 下一天。另有 `manage.all_dead`、`main.escape`、`credits`、`ending`。

## 主要命令（`lcctl help` 有完整列表）

| 阶段 | 命令 |
|---|---|
| 标题 | `title.continue`、`title.newgame confirm=true`、`title.challenge`、`intro.skip` |
| 剧情 | `story.advance`、`story.skip`、`story.skipall`、`story.choose index`、`story.dismiss`、`extract.choose`、`extract.reextract`、`expand.choose sefira`、`expand.skip` |
| 部署 | `research.options/choose/confirm`、`agent.hire`、`agent.upgrade`、`agent.assign/unassign`、`equip.list/set/unset`、`ego.extract`、`creature.observe`、`boss.toggle`、`day.start` |
| 工作日 | `manage.state`、`creature.info`、`agent.info`、`work.preview`、`agent.work`、`agent.kit`、`agent.kit_return`、`work.cancel`、`agent.suppress`、`agent.cancel_suppress`、`agent.move`、`map.passages`、`dept.recall`、`agent.click`、`bullet.fire`、`time.pause/resume/speed`、`roulette.confirm/cancel`、`day.end` |
| 结算/其他 | `result.next`、`result.retry`、`day.restart`、`day.checkpoint`、`game.title`、`credits.skip` |
| 计划/进度 | `plan.status`、`mission.list`、`codex.progress` |
| 调试 | `scene`、`screenshot`、`ui.buttons`、`ui.click`、`ui.texts`、`reflect.get`（`reflect.set/call` 需 `LC_CONTROLLER_DEBUG=1`） |

## 不作弊约束

- 玩法命令全部复用 UI 处理函数：派工 = 点隔离室 → 选工作 → 选员工；镇压/移动 = 右键条件；子弹 = 子弹窗口的目标过滤；
  雇佣/升级 = 自定义窗口的加减按钮 + 确认（同样的 LOB 花费）；E.G.O = 同样的观察等级、PE-BOX、库存检查；时间 = 速度按钮（2/3 档需研究）。
- 状态查询只读；`work.preview` 与派工窗口显示一致，未观察时返回 `null`。
- wiki 知识允许使用：抽取阶段当天第一次 `state` 会附上设施内全部异想体和候选的完整管理须知（`story.managementNotes`）。
- 管理员护栏：`key`、`day.checkpoint`、`title.newgame`、`result.retry`、`reflect.set/call` 默认被插件拒绝，只有存在 `BepInEx/config/lc-admin.flag` 时才放行（见 docs/game-api.md）。
- 计划约束：扩建、核心抑制、抽取、开工、收工、镇压、重开都按 `client/lobotomy_ctl/schedule.py` 生成的 `lc-plan.json` 校验，不符合就拒绝。放行只能用 `force=true reason=...` 或管理员标志，都会记进 `BepInEx/lc-overrides.log`（见 docs/game-api.md"计划约束"）。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)，没有收录第三方代码。
- 依赖 [BepInEx](https://github.com/BepInEx/BepInEx)（LGPL-2.1），由使用者自己安装。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 Claude Opus 5.5 编写。整理和经验文档：Claude Opus 5.6。
