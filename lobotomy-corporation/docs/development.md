# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

## 目录

| 路径 | 内容 |
|---|---|
| `mod/LobotomyController/` | BepInEx 插件（net35），命令实现 |
| `client/` | Python 包 `lobotomy_ctl`：客户端、CLI、MCP、自动驾驶 |
| `docs/game-api.md` | 游戏内部接口、插件约束、`play` 命令和 trace 的说明 |
| `docs/notes.md` | 经验与复盘 |
| `tools/` | 从自己的游戏生成数据、连续打、静音、重启游戏 |
| `tools/video/` | 从日志离线生成讲稿、字幕和镜头清单 |

## 测试

`client/tests/test_*.py` 可以逐个用 Python 运行，不连游戏，但需要上面生成的 `codex.json` 和 `mapgraph.json`。没有这些文件时只有 `test_trace.py` 能通过。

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
