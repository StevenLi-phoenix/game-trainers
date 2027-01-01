# Lobotomy Corporation 内部接口参考（反编译整理）

用自己的话整理的接口行为，不含反编译代码。来源：自己用 ilspycmd 反编译 `Assembly-CSharp.dll` 后阅读（游戏版本 1.0.2.13f1，Unity 2017.4.7f1 / Mono .NET 3.5）。
文中的 `decompiled/`、`enums`、`docs/wiki/*`、`plan.md`、`logs/` 是作者本地资料，不在本仓库；枚举可用 `tools/extract_enums.py` 从自己的反编译结果生成，`docs/wiki/` 的数据文件用 `tools/build_wiki.py`、`tools/build_mapgraph.py` 生成。

总原则：UI 按钮多数只触发 Animator，真正的工作由动画事件回调（`OnCalled()`/`OnCalled(int)`）完成。
控制器调用**按钮绑定的处理函数**（与点击完全等价），动画由游戏自己播放。

## 1. 场景与阶段

| 场景 | 内容 | 识别 |
|---|---|---|
| `Intro` | 开场 | `IntroPlayer`，`_elapsedTime>12` 自动进入标题 |
| `NewTitleScene` / `AlterTitleScene` | 标题（真结局后为 Alter） | `NewTitleScript.instance` / `AlterTitleController.Controller` |
| `StoryV2` | 抽取异想体 → 剧情 → 任务弹窗 → 扩建部门 | `StorySceneController.instance` |
| `Main` | 部署 → 工作日 → 结算 | `GameManager.currentGameManager`、`DeployUI.instance`、`ResultScreen._instance` |
| `Credit` / `EndingCredit` | 片尾 | `Credit.CreditSceneController.Controller` |

加载中：`GlobalGameManager.instance.loadingScreen.isLoading`。天数：`PlayerModel.instance.GetDay()`（0 起）。

## 2. 标题

- 继续：`NewTitleScript.ClickAfterContinue()`（私有，Continue 按钮动画结束后调用）；Alter 标题 `OnClickButton(2)`。
- 新游戏：`ClickAfterNewGame()`；Alter `OnClickButton(1)`。不删除旧存档，但下次存档覆盖。
- 挑战模式：`OnClickInfinite()`；语言：`OnSetLanguage(lang)`（kr/en/cn/jp/cn_tr/ru/vn）。
- 不存在任意天数选择，只有「最后一天」与「检查点（每 5 天）」两个快照（`SaveType`）。

## 3. StoryV2

1. `CreatureSelectUI`：`Units[i].CreatureID`，`unit.OnPointerClick()` 选择；`OnClickReExtract()` 重抽。第 21–24、46–50 天会抽两次。
2. `StoryUI`：`ProcessDialogue()` 推进（等价点击），`OnClickSkip()` 快进，`_curCmd is StoryScriptCommand_select` 时 `OnSelectSelection(i)`。
3. 弹窗：`MissionPopupUI.OnClick()`（2 秒保护）、`StorySeedUI.OnClick()`（3 秒）、`BossMissionAppearUI.checkPointUI.OnClose()`。
4. `ExpandUI`：`panels[i].script.OnClick()` → `OnClickConfirm()` → 动画 → 载入 Main。任务在此场景自动接取/完成。

## 4. 部署阶段（Main，`GameState.STOP`）

- 研究：`DeployUI.researchWindow`（`rootObject` 激活即打开）；`OnDropEvent(item)` + `OnConfirm()`；核心抑制奖励页 `_bossState`。
- 核心抑制教学：`DeployUI.SefiraBossTutorialRoot` → `OnBossTutorialEnd()`。
- 雇佣：`DeployUI.BuyAgent()` → `CustomizingWindow.CurrentWindow.statUI.{R,W,B,P}Stat.OnClickPlus()` → `Confirm()`（1 LOB + 加点花费）。
- 升级：`AgentInfoWindow.CreateWindow(agent).OnClickEnforceButton()` → 同上（REVISE 模式）。
- 分配：`DeployUI.sefiraList.GetSefiraPanel(index).AddAgent(agent)`（每部门上限 `min(5, 2+openLevel)`），撤回 `RemoveAgent`（0.2 s 节流）。
- 装备：`EquipmentModel.CheckRequire(agent)` → `agent.SetArmor/SetWeapon`（同 `InventoryItemController.OnEquipAction`）。
- E.G.O 提取：`creature.metaInfo.equipMakeInfos`，需观察等级 ≥ `level`、PE-BOX ≥ `GetCostAfterUpgrade()`、库存未满 → `InventoryModel.CreateEquipment(id)` + `observeInfo.Transaction(-cost)`。
- 核心抑制：`SefiraPanel.OnStartBossSession()`（`SefiraBossManager.IsBossStartable`）。
- 开始：`DeployUI.OnClickStartGame()`（需 `SefiraManager.StartValidateCheck`）。

## 5. 工作日

- 派工：`IsolateRoom.OnClick(左键)` → `CommandWindow.CreateWindow` → `OnWorkSelect(1..4)`（核心抑制下经 `SefiraBossManager.GetWorkId` 重映射）→ 员工槽 `CommandWindow.OnClick(agent)` → `agent.ManageCreature(...)`。
  工作 id：1 本能 R、2 洞察 W、3 沟通 B、4 压迫 P、5 工具、6 忏悔（白夜时的 One Sin）、7 钢琴即兴。
- 工具型：`agent.ManageKitCreature`；装备型归还 `ReturnKitCreature`；持续型 `currentSkill.CancelWork()`。
- 镇压（框选后右键）：条件 `!IsDead && !IsCrazy && currentSkill==null && CheckSuppressCommand()` → `agent.Suppress(target)`；取消 `ForcelyCancelSuppress()`。
  目标：逃脱的 `CreatureModel`、`ChildCreatureModel`、`OrdealCreatureModel`、`EventCreatureModel`、`SefiraBossCreatureModel`、恐慌员工。
- 移动（右键房间）：`SetWaitingPassage(passage)` + `StopAction()`；部门召回 `Sefira.ReturnAgentsToSefira()`。
- 子弹：`GlobalBulletManager.ActivateBullet(type, targets)`；解锁看 `ResearchDataModel.IsUpgradedBullet`（RESIST_P 看提拉忒尔核心抑制）。
- 时间：`PlaySpeedSettingUI.OnClickPause/OnClickResume/OnClickSpeed1..3`（2/3 档需玛尔库特研究）。
- 结束：能源 ≥ `StageTypeInfo.instnace.GetEnergyNeed(day)` 后 `GameSceneController.OnClickNextDay()`。
- 收工时还在外面的单位【源码 `GameManager.GetMoneyReward` / `GetPenaltyValueByCreature`】：只数**出逃的异想体**，第二天的 LOB 奖励按 `Penalty = {ZAYIN 0, TETH 1, HE 3, WAW 5}` 扣，有 ALEPH（或粉色军团）在外面扣光。**活着的考验单位不罚**：`OrdealManager.OnStageRelease → ClearCreatures` 直接清掉，只是拿不到考验奖励（`ordealRewards` 10/15/20/25% 能源，收工时能源已达标）和 `ORDEAL_END` 任务计数（马库特 104、格布拉 704；任务日插件的 `day.end` 会拒绝）。所以 play 收工时只等有人在打的出逃，不等考验。
- 全灭：`GameSceneController.IsAgentAlldead` → `GameManager.RestartGame()`。
- 结算：`ResultScreen.OnMoveNextStage()`（下一天）/ `OnPointerClicK(5)`（重来）。

## 6. 需要特殊点击的异想体

（另：棘刺公交 O-02-98，`Porccu.cs`。不需要特殊点击，但规则特殊：`temperanceLevel ≤ 3`（含 E.G.O 加成，即 state 的 `B`）的员工工作结果为“优”（PE 区间 [8,14,18]，≥15 箱）时在收容室里被杀；结果差计数器 −1、优 +1；计数器 2，归零即出逃。出逃后原地不动，打 5.5 内最远的员工：B≤3 受 9–24 白伤、B4 受 3–8、B5 减半，只受 5.5 内的伤害。play 的处理写在 knowledge.py：部署时用 LOB 补出一名 B4 专人，日常工作只给他；熔毁先等他，赶不及时让 B≤3 的员工按 P(优) ≤ 死亡上限选 P(差) 最小的工作。）

- 被控制员工：`AgentModel.OnClick()` 多次（樱花、寄生树、小王子、Baku、红鞋吸引）。
- Censored / 无名胎儿：轮盘 `RouletteWindow.OnClickConfirm/OnClickCancel`。
- 魔弹射手、小红帽佣兵、粉色军团：委托 UI 轮询鼠标，需另行实现（见 TODO）。
- Don't Touch Me：打开工作窗口本身就是「触碰」，控制器会照常触发后果。

## 7. 存档

`%USERPROFILE%\AppData\LocalLow\Project_Moon\Lobotomy\`：`saveData170808.dat`（剧情）、`saveGlobal170808.dat`（观察/研究/库存/任务）、`etc170808.dat`。
自动存档时机：部署阶段研究结束、开始工作日。
- **前一天的结果要等部署阶段的研究 / 核心奖励窗口关掉才落盘**（`DeployUI.CheckResearch` 窗口关闭后 `SaveData` + `SaveGlobalData`，DeployUI.cs:619-640；`ExitStage` 本身不存）。phase 是 `prepare.research` / `prepare.boss_reward` / `prepare.checkpoint` 时重启游戏，读回的是**前一天开工时**的存档：前一天的结果全部作废（第 7 周目第 37 天：提法列特核心 505 已打到 L10，停在 `prepare.boss_reward` 时重启，读回第 37 天部署、505 仍是进行中，6 人死亡也一起回退）。**重启游戏前先确认 phase 正好是 `prepare`**（`play prep` 会处理掉这些弹窗）。

## 8. 通关条件（真结局）

- 第 46–50 天固定为 Kether 核心抑制（`SefiraBossManager.IsKetherBoss`，day 索引 ≥ 45）。
- `StorySceneController.SetStoryKether` 在剧情中检查已完成的核心抑制（`MissionManager.ExistsFinishedBossMission`）：
  - 第 47 天：Malkut、Yesod、Hod、Netzach；
  - 第 48 天：Tiphereth、Geburah、Chesed；
  - 第 49 天：Binah、Hokma。
  缺任何一个即 `SetKetherGameOver()`，走坏结局并回标题。
- 核心抑制前提（`IsBossReady` + `IsBossStartable`）：该部门的抑制任务已出现（部门任务链完成）、非检查点日（天数 %5 != 0）、
  天数 ≥ 22（前四部门）/ ≥ 37（Tiphereth、Geburah、Chesed）/ ≥ 42（Binah、Hokma），且 day < 46。
- 第 50 天 Kether 最终战胜利 → `KetherLastBossBase` → `GameManager.MoveToCredit()`（`trueEndingDone=true`）→ 片尾。
- 第 47/48/49 天全员死亡会触发对应的特殊结局（`GameSceneController.CheckState`）。

### 监控镜头（camera.*）
- `camera.get`：镜头位置 x/y、缩放 ortho、画面内异想体 id 列表 `creaturesInView`。
- `camera.move x= y= | creature= | passage= [ortho=]`：等同玩家拖动/滚轮（`CameraMover.CameraMoveEvent`），ortho 最小 5。
- 依赖镜头的机制：幸灾乐祸（`LookAtMe`）在镜头内被工作时成功率强制为 0、每 5 秒计数器 -1；出逃后不在镜头内则停止一切动作（`UniqueEscape` 中 `!IsInCamera()` → `StopMovement`）。

### 不暂停运行（侯克玛抑制 / 第 49 天）
- 这两种时段每次暂停都会让随机员工死亡或恐慌（`ChokhmahBossBase.OnTryTimePause`）。插件此时会拒绝 `time.pause`（`force=true` 可强制）；`time.nopause on=true|false` 手动开关；`manage.state` 的 `pausePenalty` / `noPause` 字段表示当前状态。
- 游戏运行中每次调用约 1 帧（~17ms）；`batch` 在同一帧执行多条命令。
- 客户端 `lobotomy_ctl.realtime.RealtimeLoop`：每轮 1 次 batch 读 `manage.state`（+extra 只读命令）、1 次 batch 执行 `decide(s, loop)` 返回的动作，从不暂停；能源达标且非核心抑制日自动 `day.end`。
- `python -m lobotomy_ctl.view tick N` 在不暂停时段结束时不会暂停。

## 任务进度

- `mission.list [all=true]`（只读）：列出进行中、可领取完成、已完成的部门任务。每个任务给出成功条件的 `goal/current`、失败条件、`isGlobal`，以及已经计入的异想体（`counted`）。`nextBySefira` 列出每个部门的下一个任务及其前置要求，核心抑制任务标为 `isBoss`。
- 计数规则（见 `Mission.CheckConditions`；每天开工时 `Mission.OnEnabled` 会把计数清零，计数类任务必须当天完成）：
  - 镇压类任务只在出逃的异想体被打到 **HP≤0** 时计数。自爆或自行消失的不算，例如焦化少女的自爆。考验和子单位也不算。
  - 非全局任务只统计本部门。

## 加载死锁

- 已知触发方式：先 `game.title` 回到标题界面，紧接着执行 `title.newgame`。
- 症状：加载画面已经被关掉，但 `nowLoading` 一直为 true，加载协程没有启动，永远不会结束。这时 `phase` 返回 `loading.stuck`。
- 恢复办法：只能用 `tools/restart_game.ps1` 重启游戏。
- 预防：要开新游戏，先重启游戏，在刚启动的标题界面执行 `title.newgame`。

## 回合式推进（time.step / StepLoop）

- `time.step seconds=N`：推进 N 秒游戏时间后自动暂停，相当于玩家按空格继续、看准时机再按空格暂停。
  - 实测 1 倍速下 2 秒一步，每次都准确停在 PAUSE。
  - 惩罚期（侯克玛抑制、第 49 天）、不暂停模式开着、暂停按钮被游戏锁住（`pauseLocked`）时会被拒绝。
- `lobotomy_ctl.realtime.StepLoop(client, step=1.0)`：
  - `advance()`：推进一步并等到暂停，返回新的状态。
  - `run(decide, stop)`：循环执行"读状态 → 下一批指令 → 推进一步"。
- 适合打考验、镇压出逃异想体这类需要精确操作的时段；平时用 RealtimeLoop 按 3 倍速跑。

## 哪天有抽取：等待队列（源码，第 7 周目第 31 天）

- 抽到的异想体不是马上进设施：`CreatureSelectUI.OnClickUnit` -> `PlayerModel.AddWaitingCreature` 进队列；当天扩建把部门开到 1–4 级时 `SefiraManager` 扩建流程 `GetCreatureGenerationList(openLevel)` 把队列全部出队放进新收容室（openLevel >4 返回空）。
- 所以开到 5 级那天（第 15、30、40 天）抽到的留在队列里；第二天 `CheckUIActivateCondition` 的 `IsWaitingCreatureExist()`（第 21–25、46–50 天要 ≥2，其余 ≥1）为真，**不出抽取界面**，当天扩建（新部门 1 级）才把它放进去。第 16、31 天实测。
- `CheckUIActivateCondition` 本身（GetDay 从 0 起，第 n 天剧情 = n − 1）：<10 时 `%5==4` 不抽；18 要聂扎克或霍德正好 3 级；19、24、34、44、49、≥50 不抽；33 要赫塞德或格布拉正好 3 级；其余都抽。第 21–24 天抽两次。
- 客户端 `schedule.extract_days(run)` 按计划扩建顺序模拟这两条，第 7 周目 `validate` 要求没有抽取的天写"—"、不挂收集日。

## 抽取时自动附上管理须知（每天一次）

- 在抽取阶段（phase=story.extract）当天第一次读 `state` 时，`story.managementNotes` 会附上一组完整的管理须知：设施里全部异想体，加上今天的候选。
  - 每一项包含 metaId、code、name、risk、source（facility 或 candidate）和 tips（游戏数据里的全部须知原文，不受观察等级限制）。
- 同一天后续的读取不再附带。插件重启后会重新计数。
- 这是由框架保证的：不靠模型自觉去读 wiki，选异想体那一刻须知就在返回里。
- Python 客户端（`lobotomy_ctl.client.Client.call`）只要在返回里看到 managementNotes，就固定把它打印到 stderr。玩家脚本读了 state 却不打印时，须知也一样会出现在输出里。

## 不作弊护栏（插件强制）

- 以下命令默认会被拒绝：`key`、`day.checkpoint`、`title.newgame`、`result.retry`、`reflect.set`、`reflect.call`。
  - `result.retry` 被拒绝的原因：结算界面只在当天通关后出现，重打已通关的一天等于刷结果。
- 只有存在 `BepInEx/config/lc-admin.flag` 时才放行。这个文件由主控临时创建，用完即删；每次放行都会在 BepInEx 日志里记一条 WARN。

## 加速（`time.turbo`，第 10 周目，`Turbo.cs` / `client/lobotomy_ctl/clock.py`）

用户允许的例外，只加快整体时间流速，不改变任何结果。

- 第 1–45 天（练级，没有核心和调律者）模拟 15 帧，第 46、47 天 30 帧（`schedule.turbo`）。
- **不放大逻辑步长**：所有模型（员工、异想体、考验、工作、计时器）都在 `GameManager.FixedUpdate` 里更新，步长固定（1/1.5/2 倍速 = 0.02/0.025/0.03 游戏秒），和帧率无关。`Time.captureFramerate = 30` 让每帧固定前进 `timeScale / 30` 游戏秒，等同一台稳定 30 帧的机器。每帧的开销几乎全是显示（第 13 天：每帧 22 毫秒，其中逻辑一步 0.8 毫秒），所以帧数少、逻辑步数不变就快。
- **操控器用虚拟墙钟**：1 虚拟秒 = 30 帧。`clock.time` 代替 `time` 模块，冷却、超时、0.5 秒的决策间隔都按虚拟秒算；`sleep` 变成 `vt.wait`。
- **反应延迟不变长也不占便宜**：操控器思考时游戏最多再走 0.1 虚拟秒就停在那一帧等（原速下状态间隔中位 0.09 秒）。
- 加速期间完全不画（相机剔除所有物体、界面画布关掉），窗口稳定全黑；截图时临时画几帧。不能隔几帧画一次：窗口会快速闪烁。动画器固定成始终更新，动画事件照常。
- 只在工作日里开；发起的连接断开、20 秒没动静、离开工作日都自动恢复原速。
- 第 48–50 天原速（`schedule.TURBO_LAST_DAY`）：全程实时，第 50 天的过场走真实时间（`CameraMover` 用 `unscaledTime`）。
- 游戏里按真实时间走的计时器（`Time.unscaledDeltaTime`）：核心过关后 5 秒收工、CENSORED 失控的开场、轮盘、特效寿命由 `UnscaledPatch` 换成每帧 1/30 虚拟秒；其余只剩教程、镜头移动、对话框和声音，不影响结果，仍走真实时间。
- **对照（实测，第 10 周目第 20 天，同一阵容，每次约 530 游戏秒，`tools/compare_speed.py`）**：实得箱 ÷ 预期箱，加速 1.066、1.047，原速 1.084、1.062；每箱耗时 1.733、1.715 对 1.735、1.720 秒；每次工作受伤 6.8、5.8 对 7.4、6.3。差异在随机波动内（合计差 1.8%，标准误约 2.4%）。对照里只有黎明、正午，没有比过黄昏和科特尔日。
- `LC_TURBO=0` 关掉，做对照和验收用。`time.turbo` 不带参数返回实际倍数。

启动游戏时窗口移到屏幕外、不最小化，焦点还给原来的窗口（`tools/restart_game.ps1`）；声音在 Windows 音量合成器里静音（`tools/mute_game.ps1`）；游戏进部署界面会把鼠标锁在窗口里（`DeployUI.cs:221`），插件每帧解除。

## 计划约束（插件强制，plan.md 4.1）

### 计划文件
- 唯一来源是 `client/lobotomy_ctl/schedule.py`（按天的扩建、核心、任务、加班上限）和 `knowledge.py`（抽取、镇压规则）。plan.md 第 1 节的表格由 `python -m lobotomy_ctl.schedule md` 生成，不要手改。
- 插件读的是生成物 `BepInEx/config/lc-plan.json`。`Client` 每次连接都会重新导出（内容不变就不写），也可以手动 `python -m lobotomy_ctl.schedule export`。文件改了插件自动重读。
- 文件缺失时，依赖计划的命令一律拒绝（fail closed）；`agent.suppress` 例外，只用内置的 L3 规则。
- `python -m lobotomy_ctl.schedule check` 校验计划：记忆日、第 46 天以后、层级未到天数都不能排核心；第 5 周目中层先扩格布拉、下层先扩侯克玛；第 6 周目先扩比纳。单元检查：`python client/tests/test_rules.py`。
- `plan.status [day=N]`（只读）：计划文件路径、是否已加载、周目、某天的计划、今天已用的 `day.restart` 次数。
- 换周目：主控改 `schedule.ACTIVE_RUN`。

### 放行
- 普通规则：加 `force=true reason="<为什么计划不适用>"` 放行。没有 reason 仍然拒绝。
- 硬规则：只有已有的 `lc-admin.flag` 能放行。硬规则有：抽到"别碰我"、同一天第 4 次 `day.restart`、违反 E.G.O 规则的 `equip.set` / `ego.extract`。
- 每次放行（以及每次管理员命令）都会写 BepInEx 日志的 WARN，并追加到 `BepInEx/lc-overrides.log`。这个文件重启游戏不会清空（`LogOutput.log` 会清空）。
- 被放行的命令在返回里带 `overridden`，列出被覆盖的问题。

### 拒绝规则
| 命令 | 什么时候拒绝 | 正确做法 |
|---|---|---|
| `expand.choose` | 不是今天计划的部门。计划给的是一个按优先级排的列表：已开放、未满级的部门优先，其次是列表里第一个可扩建的；列表里一个都不能扩建时也拒绝 | 按抽取阶段 state 里的 `story.planExpand` 扩建 |
| `extract.choose` | `knowledge.extract` 里 level `never` 的（只有别碰我）硬拒绝，force 也不行；其余条目（`extract_risk.EXTRACT_RISK` 的 never/late 级，导出为 level `force`）要 force；条目带 `fromDay`（late 级）时，从那天起条目失效，改按表外规则判断；表外的从第 30 天起（`lateExtract`），观察没满、PE 又不够买满的 WAW/ALEPH 要 force。逻辑在 `Rules.ExtractProblem`。**带 force 时，只要当前可见候选里有一个不需要 force，就拒绝**，错误里写明该选哪个（`index=N 名字 (metaId M)`）；不带 force 被拒时的"Do instead"也给出这些候选 | 候选的 `extractRule` 会提前标出；`play` 的兜底见 plan.md 10.3 |
| `boss.toggle`（开启时） | 部门不在今天计划的 `cores` 里；违反先后（聂扎克必须在霍德之后） | 按 `todayPlan.cores` 开启。成功时返回 `missionsNotCountedToday`，列出今天因为核心日不会计数的进行中任务 |
| `day.start` | 返回的问题与部署 state 里的 `startBlockers` 相同：计划要求今天开核心（`coreRequired`）且有能开的却没开；有能用 PE 买到、有人能穿、库存没满的护甲没买；有人穿默认西装（id 22），而仓库里有他能穿的空闲护甲；有人身上的装备违反 E.G.O 规则（先 `equip.unset`）；超过一半主力的护甲等级低于今天能遇到的最高考验档 | 逐条处理后再 `day.start`。不拒绝的提醒放在 `warnings`：能买的武器、只有少数主力护甲不够、第 35 天起的观察缺口 |
| `day.end` | 今天计划的任务（`todayPlan.mission`）进行中但没达标，并且今天没开核心 | 继续完成任务（看 `manage.state.todayMissions`） |
| `agent.suppress` | 目标是 WAW 以上（异想体或其子单位按风险等级，考验按档：黄昏、午夜），派出的人里有低于 L3 的；违反 knowledge 的 `suppress_min_level`（如棘刺公交要求 B≥4）；目标标了 `no_suppress`（惩戒鸟） | 只派符合条件的人。整条命令拒绝，不会只派其中一部分 |
| `equip.set` | 违反 `knowledge.EGO_RULES`（导出为 `knowledge.ego`）：`never` 的装备（魔弹 200103）谁都不能配；`min_level` 的装备（红舞鞋武器 200003 要 B≥3）属性等级不够的人不能配。硬规则（`Rules.EgoProblem`） | 换别的装备。`equip.list` 里 never 的条目带 `banned`；带 `agent=` 时 `usable` 已含这条规则 |
| `ego.extract` | 要买的是 `never` 的 E.G.O。硬规则（`Rules.EgoNever`）；`Rules.BuyableEgo`（day.start 的"没买的护甲"）也不再列它 | 买别的 |
| `day.restart` | 同一天第 4 次（计数存在 `BepInEx/config/lc-restarts.json`，换天清零） | 停下来写交接文件，交给主控 |

- "主力"指存活员工按等级、属性总和排序后的前一半，至少 3 人。
- 考验档：黎明 TETH、正午 HE、黄昏 WAW、午夜 ALEPH。护甲要求是 min(考验档, WAW)，因为打午夜最低要 WAW。
- 今天的加班上限（`Rules.TodayCap`）：计划行带 `missionCap`（104 日、带 104 兜底的核心日）时，按"今天计划的任务是否已完成"选——已领奖、已关闭或今天已达标（`Rules.MissionDone`）用 `overtimeCap`，否则用 `missionCap`。加班阻断（`overtime.cap`）、`todayPlan.overtimeCap`、下面的护甲检查都用它。
- "今天能遇到的最高考验"：今天生成的考验里，按今天的加班上限能碰到的最高一档。【源码 `CreatureOverloadManager.CheckOrdealActivate`】考验在熔毁等级 L 的那次熔毁时出现，之后等级变为 L+1，所以加班上限 cap（熔毁等级到 cap 就收工）能碰到的考验是：黎明要 cap≥3，正午要 cap≥4（L=3 时 33%，L=4 时 50%，L=5 必出），黄昏要 cap≥7（L=6 时 50%，cap≥8 必出），午夜要 cap≥9。计划没给上限的当天按全部考验算。另外，上层核心抑制日不会出正午以上的考验。

### 新字段
- 抽取阶段 `story.candidates[].extractRule`：选这个候选会被拒绝（`refused: ...`）或需要 force（`needs force...`）时才出现。
- 抽取阶段 `story.reextractAvailable`：现在能不能 `extract.reextract`（研究 `reextract_creature` 已解锁，且 `CreatureSelectUI._reExtracted` 为假）。
- 扩建阶段 `story.planExpand`：计划今天应扩建的部门。
- 部署 `prepare`：
  - `todayPlan`：day、run、`cores`/`coreRequired`（有核心时才有）、`mission`、`makeup`（机动日可以补做的任务，只显示不强制）、`overtimeCap`（今天选中的上限，`Rules.TodayCap`）、`capRule`（有 missionCap 时说明怎么选）、`task`。
  - `startBlockers`：`day.start` 会拒绝的问题。
  - `warnings`。
  - `observeGap`：设施里观察没满的异想体，含 `peNeeded`、`peBoxes`；工具型只标 `kit`，因为工具靠使用次数升级。
- 工作日 `manage.state`：
  - `meltdowns`：按 fundamentals.md 8.1 排好序。`priority` 1 = 会出逃且 HE 以上，2 = 其他有计数器的，3 = 没有计数器的；同一组里剩余时间短的排前面。每项有 `secondsLeft`、`counter`、`escapes`、`handledBy`（正在工作或已被派往的员工）、`cooldown`（工作后的冷却期，倒计时暂停、也派不了工）。
    - `kind`：DEFAULT（普通）/ GOLDEN / BLACKFOG / WAVE / COLUMN（比纳的特殊熔毁），和 `events.drain` 的 `melt_start.kind` 相同。`isKit: true` 只在工具上出现，用 `agent.kit` 解除。
  - `pauseLocked`：暂停按钮被游戏锁住时才出现，内容是原因（提法列特核心、第 48 天、比纳 P3、白夜、终末鸟等）。这时 `time.pause`（`force=true` 也一样）和 `time.step` 直接报错。和 `pausePenalty` 不同：那个是能暂停但会死人。`time.step` 推进途中才被锁的，停不下来，看这个字段。
  - `hostiles[]` 里的红雾、比纳多几项：`phase`（START/P1…/END）、`action`（动作类名，没有动作是 null）、`actionElapsed`（这个动作过了几秒，只有发呆、趴下、移动有）。红雾另有 `groggy`、`stepDamage`（满 1000 放大招）、`chasing`（P4 正在追的员工）。比纳另有 `invincible`、`overloadCooldown`（下一轮特殊熔毁还在冷却）。读不到时给 `bossInfoError`。
  - `warnings`：剩余不到 20 秒、没人处理、也不在冷却的熔毁；能源已满但不能加班时，提示 `day.end`。
  - `todayMissions`：今天计划的任务，加上已经开始的常驻任务（霍德 304，从第 17 天起），每项有 goal/current/cleared。核心日不显示。
  - `overtime`：只在能源已满且不是核心日时出现，内容是 `allowed`、`cap`、`meltdownLevel`、`blockers`。阻断原因有：熔毁等级到了上限；有异想体出逃；有考验单位存活；超过 1/3 的主力 HP 或 SP 低于 50%（或恐慌）；今天的任务已完成；下一次熔毁会出考验，但不到一半主力穿够等级的护甲。
- `day.end`：成功时，如果本来还可以加班，会附一条 `note`（只提醒，不拒绝）。
- 结算 `result.missions`：进行中任务的 goal/current/cleared。
- `codex.progress`（只读）：返回 `maxed/total`（`all_for_codex` 共 74 只）和未满的清单 `missing[]`，每项有 metaId、code、name、observeLevel、inFacility、`peNeeded`/`peBoxes`；工具型给 `kitUses`/`kitUseTime`。

### 客户端
- `lobotomy_ctl.realtime.handle_meltdowns(client, state)`：对没人处理、不在冷却的熔毁，各派一名空闲员工。选人时遵守 knowledge 的门槛和禁止的工作类型，同部门优先，其次选成功率最高的；熔毁时不看 `min_prob`。只在需要时发一次 `work.matrix`。`RealtimeLoop` 和 `StepLoop` 每轮都会先执行它（`meltdowns=False` 关闭）。
- `lobotomy_ctl.policy.should_overtime(state)`：读插件的 `overtime` 字段。计划没给上限时返回 False，交给玩家自己判断。`RealtimeLoop` 的自动收工和 `play` 都用它。

## 玩家命令 play（`client/lobotomy_ctl/play/`）

玩家逻辑只有这一份。`lcctl auto --days N` 就是连续执行 N 次 `play day`。

### 命令
在 `client/` 下运行，Git Bash 里先设 `PYTHONUTF8=1`：

| 命令 | 做什么 |
|---|---|
| `python -m lobotomy_ctl.play day` | 从当前阶段开始，走完这一天：部署 → 开工 → 工作日 → 结算 → 追加交接文件 → `result.next` → 第二天的剧情、抽取、扩建。最后停在第二天的部署阶段 |
| `python -m lobotomy_ctl.play status` | 只读。打印当前阶段的决策摘要：抽取候选打分、部署人员装备和 `startBlockers`、工作日能源和敌对单位、计划 |
| `python -m lobotomy_ctl.play prep` | 只做部署，不开工。用来先看摘要、调整，再用 `play day` 继续。部署可以重复执行，只补还没做的 |
| `python -m lobotomy_ctl.play story` | 只推进剧情，到部署阶段为止 |

返回码：
- 0：完成。
- 2：同一天失败 3 次。已经 `day.restart` 回到部署阶段，交接文件已写，交给主控。
- 3：需要模型处理。可能是 `day.start` 被拒绝、工作日卡住、停在抽取阶段，或者扩建卡住（计划里的部门都不可扩建、插件又拒绝跳过：改 schedule 或用 `--expand`）。

### 模型的判断点（参数和覆盖文件）
- `--pick N`：抽取时选第几个候选，可以写 index 或 metaId。第 21–24 天抽两次，用逗号分隔，比如 `--pick 2,0`。
  - 不给就选分数最高的。打分规则在 `story.score_candidate`。
  - 所选候选需要 force 时，再加 `--force-reason "..."`。
- `--stop-before-extract`：走到抽取阶段先停下，打印候选打分，退出码 3。看完后用 `play day --pick N` 继续。和 `--pick` 一起给时，先用掉给定的 pick，再停在下一次抽取。
- `--expand SEFIRA`：指定扩建的部门。默认按插件给的 `story.planExpand`。
- `--overtime plan|no|yes`：
  - `plan`（默认）：按 `policy.should_overtime` 决定是否加班。计划没给上限的日子不加班。
  - `no`：能源一满就收工。
  - `yes`：只要插件判定可以加班就加班。
- `--override FILE`：JSON 文件，可以有两段：
  - `prepare`：`research`（研究 id）、`hire`（雇几人）、`reserve`（保留几点 LOB）、`upgrades`（`[{"agent":3,"W":3}]`）、`assign`（`{"<id>":"HOD"}`）、`equip`（`{"<id>":instanceId}`）、`observe`（false 表示不买观察）、`start_force_reason`。
  - `work`：日常派工规则。键是 metaId 或编号，值可以有 `never`、`min_prob`（硬下限）、`works`、`priority`（越小越先派）。另外 `_min_prob` 按风险等级给硬下限（默认没有），`_risk` 改风险门槛（`{"death": 0.03, "panic": {"W": 0.03, "B": 0.12}, "drop": {"1": 0.08, "2": 0.25}}`），`_no_normal_work` 停止全部日常派工。
- `--ot-level N`：和 `--overtime yes` 一起用，熔毁等级到 N 就收工。计划不设上限、又没有考验的日子（第 4–5 天）用它加班练级。
- `--work-override FILE`：只写 `work` 段的 JSON 文件。

### 写死在代码里的规则（不交给模型）
- 计划：扩建、核心、加班上限、人员里程碑（`schedule.STAFF_TARGETS`）、304 预留 LOB（`schedule.L5_RESERVE`）、ALEPH 目标（`schedule.ALEPH_TARGETS`）、当天的抽取白名单（`Day.extract_only`，如第 13 天 WAW 以上只选 ALEPH 目标；`story.score_candidate` 对单外的高风险候选扣 200 分）。
- 异想体规则：属性门槛、禁做的工作、最低成功率、`no_work`、`no_meltdown`、`lock_after`、`camera_away`，都在 `knowledge.py`。
- E.G.O：护甲先买，再买武器，买到游戏拒绝为止；观察买完以后再买一轮。`knowledge.EGO_RULES`（按源码一次排查全部 E.G.O 脚本和 resources.assets 里的装备 XML）：魔弹武器 200103 不买不配、身上有就卸（XML `splash iff="false"`，穿透整条走廊连同事一起打；第 14、15 天打死 8 名同事）；红舞鞋武器 200003 只配自律 ≥III（低于时每击扣自己 4% 最大精神）；猩红之疤 200032、钴蓝之疤 200033 在持有者 HP ≤50% 时穿透攻击不分敌我，持有者参战要 HP ≥65%、低于 55% 就撤。判断依据 `WeaponModel.cs` 116 行 `actor.IsHostile(unit) || !splashInfo.iff`。
- LOB：304 补最后一级 → 专人补级 → 雇人 → 新人 R/W 到 II → 剩下的（留出 304 预留和最多 3 人的补人钱）给 L5 候选（等级和最高的 6 名）买 R/W/B，先补等级和 15 的人，再买最便宜的一级，不点正义（`prepare.spare_lob_upgrades`；覆盖文件 `prepare.spare_lob=false` 关掉）。
- 配装：贪心，等级高的员工先挑，挑能穿的最高级。同级里先拿要求高的那件，把没有要求的留给属性低的人。
- 加班：插件的 `overtime.blockers` 只剩暂时性原因（考验单位活着、出逃、主力残血）时不收工，停派日常工作最多等 90 秒游戏时间（`workday.transient_blockers`）；到上限、任务完成、护甲不够才收工。
- 熔毁：`realtime.handle_meltdowns`。成功率 ≥30% 的人优先，其次同部门（黑天鹅之梦属性 I–II 全是 0%，同部门的弱员工去了只会结果差、掉计数器）。
- 计数器只掉一次的结果（knowledge `counter_once`，黑天鹅之梦的普通/差）：工作日记下当天出现过的 `feeling`，之后派工不再把它算进掉计数器概率。
- 有敌对单位时用 `realtime.HybridLoop`，每步推进 1 秒。
- 正午以上的考验和 WAW 以上的出逃：L1–2 躲进收容室（同一人 20 秒内不重发）；凑够 3 名 L3+、穿 HE 以上护甲的人才成组去打（最多 5 人，同部门优先；绿色正午只用本部门，其他可以跨部门补人），凑不够就不打。参战者 HP <35% 撤回本部门收容室；正午以上考验在场时，正在打任何敌人的 L1–2 也撤。紫色正午落地前不派人，落点走廊里的人先撤。
- 日常派工（`play/workvalue.py`）：没有一刀切的成功率门槛。对每个（员工, 异想体, 工作）按源码经验公式估经验（PE 箱数 × 等级系数 × 基础系数 × 受伤系数，fundamentals.md 4.2），按工作伤害 × 护甲系数 × 等级差倍率和员工**当前** HP/SP 用二项分布算死亡、恐慌概率，按 knowledge 的 `counter`（各结果掉计数器的概率，来自脚本）和当前计数器算掉计数器概率。门槛：死亡 ≤3%；恐慌按最高属性 W/P ≤3%、R ≤6%、B ≤12%；掉计数器 计数器 1 时 ≤8%、2 时 ≤25%、更高 ≤50%。过门槛的按 经验 × 属性权重（最低的一项 ×1.3）+ E.G.O 未买满 +1.5 + 同部门 +0.3 − 0.4 × 今天已做次数 全局贪心分配。详细日志里每次派工都记 exp/death/panic/drop，被拒的组合每 20 轮记一次 `rejects`。
- 贪婪之王 O-01-64（knowledge 100039，`MagicalGirl_2.cs`）：日常不做、不镇压。熔毁超时 `ExplodeOverload` 把计数器设 0，必定出逃，所以熔毁总要处理：`realtime.min_escape_pick` 在空闲员工里选出逃概率（0.7·P(差)+0.5·P(普通)，22 箱、≥16 箱为优）最低的组合，死亡概率 ≤10% 的优先，不排除 L5 候选；没观察过的工作显示成功率是 null，按 codex 成功率 + 自律等级下限/500 估（`realtime.est_prob`）；派工时 stdout 打印成功率、P(优)、出逃概率。它在外面而能源已满时立刻收工（`end_day_if_out`）。
- 无名怪婴（100017）的熔毁同样按出逃概率最低选人：它哭泣时每 40 秒让同部门所有异想体计数器 −1（第 19 天因此放出了同在霍德的贪婪之王）。猩红黎明的小丑在收容室门口变戏法 20 秒会让那只异想体计数器 −1（`CircusDawn.TrickSuccess`），所以和贪婪之王同部门的小丑最先派人（`workday.fight_order`）。
- L5 候选按 `level` 判断（只算原始属性）；state 的 R/W/B/P 含饰品/E.G.O 加成，LOB 只补加成抬不动等级的属性（`prepare.safe_stats`）。
- 惩戒鸟出逃是唯一的加班阻断时（`workday.bird_feeders`）：派 1–2 名空闲的 L1–2（HP ≥50%）`agent.move` 到它所在的走廊给它啄，啄满 8–12 HP 它就回家（`SmallBird.cs`）；只移动，不攻击；正午以上考验在场时不派。
- 惩戒鸟（修订，第 21 天）：只要它在外面、没有正午以上考验和 WAW 以上出逃，就派 1–2 名空闲 L1–2 去它的走廊（不再要求"唯一的加班阻断"；第 20 天旧规则只喂了 7 秒）。`SmallBird.UniqueEscape` 只在自己当前走廊挑目标、排除工作中（MANAGE）的人，按实际掉的 HP 累计 8–12 回家，所以红抗差（`combat.defense.R` 大）的人优先。
- 紫色黎明（`OutterGodDawn.cs`）：`OutterGodDawnOrdeal.MakeOutterGods` 在每个开放部门的随机走廊（非部门主房间、非电梯、非 HUBSHORT）各放一只；生成后 60–70 秒（`boomTimer`）没被打到 HP 0 就自爆，`OnBoomEnd` 对它所属部门的员工白 10–14，并把该部门所有没出逃的异想体计数器设 0（能出逃的全部出逃）。不能阻止，只能提前打掉（HP 190，白 1.5）。`workday.dawn_assign`：按自爆代价排序（该部门能出逃、计数器 >0 的异想体数，有贪婪之王 +100），每只配 3 人（代价 ≥100 配 4 人），先本部门再跨部门（第 19 天按顺序每只挑 5 人，第 4 只 30 秒没人去）。
- 紫色正午（`OutterGodNoonOrdeal.MakeOutterGod`、`OutterGodNoon.GiveAttackDmg`、`OutterGodNoonAnim.DownAttack`）：前 5 个开放部门各落一只，落点是该部门随机一个 `SEFIRA` 或 `DEPARTMENT` 类型的 passage（`map.passages` 的 `type`），不落走廊和收容室。出现后开门、0.75 秒落下，第 24 天从出现到落地约 2 秒。落地对**该部门自己的员工和文职**（`sefira.agentList`）里、与它在同一 passage 的人红 100（range 100 = 整个房间）；别的部门的人、收容室里的人不受伤。之后每 30 秒施法一次，让本部门随机一只异想体计数器 −1，平时攻击是 7 内黑 1–2。出现后再撤来不及，只能提前撤：`workday.noon_imminent` 判断熔毁等级 3–5、今天没出过正午、熔毁槽（`meltdownGauge/meltdownMax`）差 3 格就满时，`main_room_evac` 把主房间里的空闲员工挪进本部门收容室（日志 `PREHIDE`）。收容室按地图最短路选最近的一间（`workday.nearest_room`，本部门和所在部门的；落点撤离 `EVAC` 同样）：第 8 周目第 15 天旧选法（`id % n`）把马库特主房间的人派去最远的收容室，路过另一间主房间时正午正好落下，死 1 名 L5。
- 任务 10「我只是想当一个好人」（resources.assets 任务 XML）：`isGlobal="true"`，只有 `SUPPRESS_CREATURE_BY_KIND ≥4`，没有等级条件、失败条件。计数规则和可用的出逃者见 plan.md 9.3 表。
- 加班暂缓（`workday.keep_holding`）：只被考验单位/出逃/主力残血挡住时停派等 90 秒；之后敌对单位总 HP 还在掉、按最近 30 秒的速度 90 秒内能清完，就继续等，最多 300 秒。
- 加班停滞（`workday.ot_stalled`，第 8 周目第 1 天）：加班中熔毁等级和槽 180 秒游戏时间不动（日常工作全被 `workvalue.acceptable` 拒，比如设施里只有计数器 2/4 的 1.76 兆赫）就收工；暂缓期间重新计时。
- 缺计数器规则的兜底（第 6 周目第 21 天红舞鞋缺规则、掉计数器概率当 0，死 4 人）：有计数器（codex `qliphothMax` > 0）、knowledge 里没有 `counter`/`agent_drop`、又不在 `knowledge.NO_RESULT_DROP` 白名单（每只附源码依据）的异想体，`knowledge.rule()` 一律补 `UNKNOWN_COUNTER`（差 100%、普通 50%）。`play prep` 摘要逐日报出设施里缺规则的（`prepare.missing_rules_line`）。歌唱机（`SingingMachine.OnEnterRoom`）计数器 0 时进门的人被扔进去，`enter_trap: "zero"` 只在计数器 ≤0 时不派。
- 亡蝶葬仪（`Butterfly.OnReleaseWork`）：员工 P<3 必掉 1、R>3 必掉 1（含 E.G.O 加成），差再 80% 掉 1。knowledge 的 `agent_drop`，workvalue 把它算进掉计数器概率（以前缺这条，P≤2 的人日常做它，几乎每天出逃）。
- 霍德 10（`play/hod10.py`，计划任务或补做里有 10 且进行中时启用）：全天跟踪 `knowledge.HOD10` 目标（宇宙碎片 → 亡蝶葬仪 → 雪橇鲁道夫）出逃后回收时任务计数是否增加；能源满后停日常派工，没有考验单位、能打的出逃者在场且击杀队（`hod10.kill_team`：L3+、HE 护甲以上的 4 人，覆盖文件 `work._kill_team`）至少 3 人 HP/SP ≥60% 时，对下一只派掉计数器期望最高、死亡 ≤3%、恐慌按最高属性（W/P 3%、R 12%、B 25%）可接受的工作逼它出逃；出逃者只由击杀队打。L5 候选、击杀队不去逼。目标用完仍不够 4 种 -> `stuck`（退出码 3）；当天贪婪之王出逃 -> 失败重开（任务日不能收工，击杀队要过走廊）。
- 霍德 10 的白雪公主的苹果（第 24 天加入，knowledge `HOD10` 的 `by_weapon`/`ranged`；`SnowWhite.cs`）：出逃后不移动，瞬移到任一开放部门的随机走廊（不含部门主房间、电梯），每 2 秒向两侧各铺 0.5 藤蔓，铺满就施法 6 秒瞬移到下一条；只打同一走廊里离藤蔓 <1 的员工，每人每 4 秒黑 20–25；HP 800，防御 R0.5 W1 B0 P1.5。平时照旧 `no_suppress`/`end_day_if_out`；霍德 10 当天它最先放，只由按武器挑的击杀队打（`hod10.kill_team(meta=)`：每击期望伤害 = 平均伤害 × 防御倍率 × 等级差倍率，射程 <10 打对折，× (1 + 0.15 × (等级 − 3))）。部署时 `prepare.h10_loadout` 把对它伤害最高的武器（余香、刺耳嚎叫……）配给等级最高的 4 人。HOD10 目标出逃 240 游戏秒没打死就放弃：补做日照常收工，任务日退出码 3。**第 24 天实测打不动，已停用**（knowledge `HOD10_ALL[100023].off`；`HOD10` 只含启用的目标，插件的 no_suppress 也只对启用的 HOD10 目标放开）：远程的人照样站进藤蔓（`agent.move` 只能指定走廊），黑伤同时扣 HP 和 SP，霍斯（B1.3）每 4 秒挨 25–31；约 60 秒打掉 256 HP，罗伯特斯和两名路过的员工死亡。
- 霍德 10 的小红帽雇佣兵（第 28 天加入，knowledge `HOD10[100032]`，`RedHood.cs`）：`self_escape`，不逼，别的异想体每出逃一次它的计数器 −1，第 3 只普通目标出逃时它跟着出来；击杀队是穿 WAW 护甲的 L5（`team_armor`/`team_level`/`team_size` 5），按武器挑，和普通击杀队分开（`hod10.teams`）；它计数器只剩 1 时，逼下一只之前两队都要就绪（`hod10.released_next`）；超时 420 秒。其他日子照旧 `end_day_if_out`。
- **第 28 天实测打不动，已停用**（`HOD10_ALL[100032].off`）：计数器预测正确（第 3 只雪橇鲁道夫出逃 3 秒后它出来），但先到的 Kim Nari、塔西亚（R0.6 WAW 护甲）每 1.2 秒挨两下红 9–10.7，每人约 17 HP/秒（打正面整条走廊，人多不分摊），6 秒内两名 L5 死亡；全队约 70 伤害/秒打 1000 HP 要 15 秒以上。
- 贪婪之王、白雪公主的苹果这类 `end_day_if_out` 异想体在收容室外时（`workday.roamers`），日常派工只派本部门的人去本部门的收容室（`pick_work(same_dept=True)`），它所在走廊的部门整个停派（`roam_sefiras`）：跨部门派工要穿过它冲锋/铺藤蔓的走廊。
- 梦中的洋流 T-02-71（`Shark.cs`）：自律 1 的员工做完必掉计数器，只给 B≥2；出逃后冲过下药走廊，路线上每人红 150，不当霍德 10 目标。次元衍射变体 O-03-88：结果差掉计数器（`counter BAD`）。
- 正午队（plan.md 9.7）：活着的 L3+、护甲 HE 以上的人（覆盖文件 `work._noon_team` 可指定 id）可以跨部门打绿色正午；本部门的人先上，凑够 3 人才出击。
- 304 完成前的 L5 候选（`schedule.L5_CANDIDATES`，按名字）：还不到 L5 时日常只做表里的工作类型，不做 WAW 以上，HE 成功率 <70% 不做；候选或任何 L4+ 死亡就判失败、`day.restart`。第 6 周目第 8 天起，候选的派工分里经验 × 2（`workday.CAND_EXP_MULT`）：收容室比人少时新人原始经验更高，主力一天只做 0–2 次。
- 工具型异想体的熔毁不处理（agent.work 会被拒绝；使用工具可能有代价），超时只扣能源。
- 有异想体在外面且有人在打时，不派新的日常工作。没人能打的（如棘刺公交、凑不够 3 名 L3+）只停它所在部门的派工，收工时也不等它（出逃 HE 扣 3 LOB）。
- 失败判定：全灭；死亡 ≥ max(4, 开工人数/3) 且能源没满；能源满了但死亡 ≥ max(3, 开工人数/4)（`workday.too_many_deaths`）；开工 90 秒后能源仍为 0。失败就 `day.restart` 重来，第 3 次失败后停下。

- WAW 护甲来源（第 29 天，`schedule.ARMOR_FARM`）：没买满的 WAW+ 护甲来源（现在只剩梦中的洋流）派工分 = 经验分 + `pePoint`(2) × 箱数 × 成功率（期望 PE），不扣轮换分，同一熔毁等级内可以再做（`CreatureModel.GetRedusedWorkProbByCounter`：WAW 每做一次 −4%，插件的显示成功率已含）。梦中的洋流观察等级 = stat + defense + 全部工作区域 + 全部看护区域各 1（`CreatureObserveInfoModel.GetObservationLevel`），所以观察 3 最便宜是工作 4 区（28）+ stat（20）+ defense（20）。
- 703 的三只 ALEPH（第 7 周目，主控 2026-12-14 定）：碧蓝新星日常不做，熔毁和日常只给 W5 B5、自律数值 ≥78 的人（knowledge `min_level`/`min_stat`），W4 B5 只在 703 逼出逃时用（`provoke_min_level`，`hod10.provoke_pick` 传 `provoke=True`）。CENSORED（只派 L5）、沉默乐团日常可以做，用来攒 PE：E.G.O 没买满加 `pe_priority` 3.0（不算 WAW 护甲来源，一个熔毁等级只做一次）；掉计数器上限按 knowledge `work_drop`（计数器 2 时 ≤10%、计数器 1 时不做，比默认严）；CENSORED 的 `panic_drops` 把恐慌概率并进掉计数器概率（精神 ≤0 也 −1）。碧蓝新星在设施里时，日常工作做完后预期精神低于最大精神 70% 的不派（knowledge `facility_sp_floor`，`workday.sp_floor_reject`）。
- 魅惑唤醒（第 7 周目第 33 天）：插件 `agent.click` 只在游戏运行时执行，被魅惑的员工本身算敌对单位，`HybridLoop` 回合式一直停在暂停，连点 25 秒全被拒，亨特（L5，CENSORED 武器 + 新星之声护甲）被樱花献祭（`Sakura.Sacrifice`），装备一起没了。现在回合式时点击和 `time.step` 放在同一批、紧跟其后（`time.step` 同步恢复运行）。
- 703 暂停开关（第 7 周目第 33 天三次失败后，主控 2026-12-14 定）：`schedule.HOLD_703 = True` 时 `schedule.provoke_missions` 把 703 从逼出逃任务里去掉（workday 和 `prepare.h10_today` 共用），不逼 ALEPH 出逃、不配 703 击杀队；三只按普通高危异想体处理（熔毁照常派、日常按 knowledge 规则），出逃且能源够就收工（knowledge `end_day_if_out`）。新打法（plan.md 12.12）已交付，开关由主控改；改成 False 时 `tests/test_play.py` `test_run7_hold_703` 里断言 True 的那行一起改。
- 703 先打后攒（第 8 周目，`hod10.MISSIONS[703]["front"]`，`workday._front`）：开工先不派日常，逐只放出来打：沉默乐团 → 碧蓝新星 → CENSORED；打完再攒能源，达标就收工、不加班（`crew_day`）。`_orch_moves` 按 `hod10.orchestra_role` 让每人只在自己颜色的乐章上场；闲人去主房间回精神（`_front_rest`）；这一阶段不躲收容室、不预躲正午、不留守。放弃条件：`FRONT_WAIT_S` 180 秒没推进、总共 `FRONT_MAX_S` 1200 秒、同一只 `FRONT_TRIES` 2 次没打死、能放的目标不够、超时没打死 → `front_verdict`：重开（留 1 次给日常）或当天放弃、转日常。
- 熔毁留守（第 8 周目第 35 天后）：`melt_keepers(sef_of=…)` 多看一条——703 的 ALEPH 此刻没有一个有空又能做的人在 35 秒内走得到（`out_of_reach`）就另派 1 人；`post_guards`：考验、出逃时每个有这类异想体的留守部门留 1 个能做完熔毁的人在岗，敌人进了他的部门才动手（黄昏、午夜按各自流程，不留）。
- 碧蓝新星全设施白伤的打法（第 7 周目第 33 天后重做，`play/hod10.py` 的 `drain_*`、knowledge 100058 `drain`、100008 `hold_while`）：
  - 源码：攻击 = 施法动画打开 `BlueStarAttackEffect`（停 5 + 内爆 1 + 外爆 2 秒），外爆碰撞框扫过的单位各挨一次 `GiveGlobalDamage`（`BlueStarAttackCollider.CheckCollision`），计时 `Random.Range(8, 5)`（`BlueStar.cs:59`）；伤害 `DamageInfo(W, 20, 15)`（:47）× 护甲 W × 等级差（攻击等级 5）。实测第一下在传送完 ~9 秒，之后平均 6.4 秒一下。在外时恐慌 = 死（`OnNotice` :287-293 + `UniqueEscape` :145-147）。
  - **文职必死**：每下每个文职 20% 被选中（:314），`new BlueStarBuf(this, lazyStart: true)` 但构造函数没存 `lazyStart`（`BlueStarBuf.cs:12-17`），`Init` 立刻 `InitAction -> Die()`。文职数 = 每个开放部门 `min(10, 开放等级×2)`（`Sefira.InitOfficerGroup:467-482`），第 33 天约 70 人：第 2 下左右累计死 25 人 -> 大鸟（每死 5 人 −1，计数器上限 5，`BigBird.OnNotice:969-998`）必出逃。没有办法加计数器上限、保护文职；大鸟在外时不再听死亡，打回去计数器回 5 又会出来 -> `hold_while`：碧蓝新星在外时不打大鸟（除非它在碧蓝新星所在部门），大家避开它的部门（`bird_sefiras`）。
  - 回收容室只有 HP 打到 0（`OnSuppressed`），没有时限。
  - 代码：`drain_pulse`（每下扣多少精神）、`drain_panic_s`（几秒打空，含白盾 50、主房间回精神：没有出逃者 2.0/秒、有出逃者 1.0/秒、路上 0.5/秒）、`weapon_dps`（`weapon_eff` / codex `attackSpeed`）、`drain_fighter`（对它每秒 ≥1.9 才去打，其余人 `drain_shelter` 去没有出逃者的部门主房间回精神）、`drain_estimate`（按到场时间累计伤害、打的人恐慌后不再输出、白盾一个个给最早恐慌的人）、`drain_expected`（8 个落点各估一次）、`drain_go`（有重开额度：估计死亡 <2 的落点 ≥75% 且这些落点平均 ≤1；没有额度：全部落点平均 ≤1）、`drain_stages`（击杀队按每秒伤害交替分到集合部门；方案从 `DRAIN_STAGE_OPTIONS` 里挑，`workday._drain_ideal` 703 当天开工就算，不行整天不做 703）。
  - 大鸟（`BigBird.cs`、`BigBirdAttractBuf.cs`）：在外时每 10–12 秒在**它所在部门**挑一个不在工作的人魅惑（40% 先挑文职，员工挑 maxHp 最低的，`TryAttract`）；被魅惑的人 FIRST 0–15 秒受伤 ×0.5、SECOND 15–40 秒 ×0、THIRD 40 秒起 `Uncontrollable_BigBird` 走过去被吃；人和它不在同一部门就解除（`CheckAvailable`）。2.75 内先吃被魅惑的，再吃 HP ≤30% 的员工，再 30% 吃文职（`CheckDeadScene`）；吃人动画期间不受伤（`CanTakeDamage`）。一直在走（`MakeMovement`：去被魅惑的人那里或随机巡逻点）。警报分：考验开始 + 风险分（TETH 20/HE 40/WAW 60/ALEPH 75）÷ 开放部门数，出逃同样加，员工死 +4、恐慌 +2，>50 才 LEVEL2（`PlayerModel.EmergencyController`）。插件 `state` 的员工带 `attracted`（FIRST/SECOND/THIRD，只在被魅惑时出现）。
    - **修正（第 7 周目第 37 天 trace）**：`CheckDeadScene` 每帧（不在施法时）先吃它**面前 2.75 内带魅惑 buf 的人，不看阶段、不看 HP**；施法成功（`SuccessCast` 加 buf）后动画放完约 1.6–1.8 秒就检查，之后 `GetMoveTarget` 先朝被魅惑的人走。在打它的人（近战、射程 10 的沉醉也一样，员工会走到它身边）一被魅惑就被吃：第 37 天 7 名满 HP 的 L5 都是 `attracted None>FIRST` 后 1.6–1.8 秒死。员工比它快（`AgentModel.GetMovementValue` 4 + 移动/25，它 `metaInfo.speed × 1.5`），所以 `charm_exits` 对任何阶段都马上走出它的部门，回合式步长减到 0.5 秒（`bird_step`）。
    - 计数器为什么掉（trace `pev.qliphoth` 的 `why`）：第 37 天全部是 `BigBird.OnNotice<Notice.Send`，即文职死亡（每 5 人 −1）。绿色正午 20 秒杀 25 个文职（5->0 出逃）；紫色正午（`OutterGodNoon.GiveAttackDmg`，从天而降，落点所在部门的主房间/走廊里所有员工和文职）一下压死 20 个文职（5->1）。补不回来，只能集合等它出来。
    workday：`stage_targets`（knowledge `stage_at`）、`charm_exits`；prepare：`observe_regions` 在前 6 个区域买完仍不够护甲要的等级时接着买 care_*。
  - workday：`_drain_prep`（放之前第一次按理想条件算可行性，不行就 `h10_gaveup`；之后按现在的精神/位置算，`drain_go` 才放；能源达标后去集合），`_drain_landing`（出逃时按实际落点估计，死亡 ≥2 且有额度 -> `stop` 判 `day.restart`），`fighters_for` 只派 `drain_fighter`，`held`（大鸟），`DRAIN-SHELTER` / `DRAIN-STAGE` 日志。prepare：白伤日 `plan_equip(w_first=True)` 同级护甲先拿白伤系数低的。`hod10.mixed_pick` 同类型里每秒伤害高的先（沉默乐团乐章 2 只吃黑）。`realtime.passage_travel_s`。
- 熔毁（第 29 天修订，`realtime.min_escape_pick`）：`meltdown_min_escape` 的异想体只在死亡 ≤0.3 的组合里选期望损失（死亡 × 员工价值 + 出逃 × knowledge `escape_loss`）最低的；都超过 0.3 时比较派损失最低的人和不处理（超时必定出逃，损失 = `escape_loss`；能源已满、`end_day_if_out` 时按 0.5），派的损失更小才派，stdout 写明依据。员工价值：L4+ 3、L3 1.5、L1–2 0.7（`realtime.MELT_AGENT_VALUE`）。
- 黄昏（第 29 天，`play/dusk.py`，104 用）：`OrdealGenInfo.CreateRandomDusk` 只有琥珀/猩红/绿色；白色黄昏（FixerOrdeal）只在科特尔核心日生成，出现就退出码 3。琥珀一出现就失败 -> `day.restart`；提法列特核心日例外（第 38 天源码核实，`dusk.amber_*`）：琥珀黄昏只在横向走廊里走和瞬移（`BugDuskOrdeal.cs:23-65`、`BugDusk.cs:464-483`，主房间/电梯/收容室不在候选里），只打同一 passage 正面 3.5–4 内（`BugDusk.cs:244-275`、`:485-493`），收容室安全；走廊躲不开（每走完一条就瞬移到全设施随机一条）。插件 `agent.move` 会把等待房间设成目标 passage 并关掉自动反击，做完工作就留在那个收容室，再做同一只不出门。所以第一次看到琥珀黄昏时估计"不在收容室里的人各穿一次走廊 + 之后熔毁处理人穿行"的死亡（`amber_push_estimate`：同走廊概率 1−exp(−虫数/横向走廊数×(1+18/8.5))、正面 0.5、挨 1 下 0.6/2 下 0.4，伤害 60×护甲红系数×等级差倍率），≤3 人就推：全员进本部门收容室待命（`park_moves`），只派人已站在该异想体收容室里的工作（`pick_work(local=...)`），不打虫、不做黄昏/午夜前回血；>3 人照旧重开。38 人满血时估计约 1.2–1.4 人（WAW 护甲一击 30–50 扛得住两下，TETH/HE 红系数 >1 的人挨两下会死）。绿色：WAW 队（WAW+ 护甲的 L3+）同一时间只打一个目标，先清焦点工厂走廊里产出的机器，再拆工厂（黑伤武器的人先派），工厂拆完再清机器。猩红：按 x 坐标判断在滚动时不派新人，停下 ≥0.8 秒再派，一次打一只；两只都死后生出的正午、黎明交给普通逻辑。黄昏在场时日常派工全停，WAW 队以外的人躲进本部门收容室；队员 HP <50% 或 SP <50% 撤回本部门主房间（`Sefira` 回复：每 10 秒 6 HP/6 SP），HP 75% 再上。黄昏前：熔毁等级 6/7、今天没出过黄昏、熔毁槽差 3 格满时，WAW 队有人 HP/SP <90% 就停派全部日常工作、让他们回主房间（HP <75% 补 HP 子弹），最多 150 秒。
- 午夜（第 34 天写，第 37 天第 4 次前重写，`play/midnight.py`）：`OrdealGenInfo.CreateRandomMidnight` 琥珀/绿色/紫色各 1/3，开工生成。提法列特核心通关只看熔毁 10 级，熔毁槽按**开工**计数（`UseSkill.OnEnterRoom`），午夜出现后只差约 13 次开工 -> 三种都不打、不重开，日常派工照常推到 L10（旧规则"午夜在场停派日常、琥珀/紫色重开"会让槽永远不满）。午夜单位和琥珀午夜生的黄昏/黎明不打（`midnight.family`），别的出逃照常处理；停派部门 `midnight.push_blocked`（琥珀：虫所在主房间的部门；绿色：耶索德）；空闲挨打的人挪进收容室 `midnight.exposed_idle`（琥珀：站在主房间；紫色：站在神龛走廊；绿色：站在耶索德）。琥珀午夜出现后琥珀黄昏不再触发重开。午夜前回血（`midnight.heal_due`）保留。依据见 ordeals.md 第 5 节【源码】。第 38 天第 1 次实测：绿色午夜出现后照常派工，45 秒只开 6 次工，激光 50 秒杀 8 名 L5 -> 加**齐射**：提法列特日 L8 槽差 3 格起停派（先等午夜前回血），凑够"L8 还差的（扣路上的）+ L9 整槽 + 2"份工作（风险门槛放宽为 `midnight.BURST_RISK`：结果在过关后才结算）一次全派（`burst_need`/`burst_go`，凑不够等 150 秒后有多少派多少）；第一个进门触发午夜，其余推满 L9。绿色午夜出现时 L9 还差 >4 次（扣路上的）且有重开额度 -> 重开（`green_restart`）。齐射还没实测（第 38 天第 2、3 次都在 L6/L7 遇琥珀黄昏重开）。
- 研究名（第 37 天）：插件 `research.options` 的 `name` 改用 `r.info.GetDesc().name`（游戏 `ResearchPanel.SetUI` 的取法；以前用不存在的本地化键 `Research_<id>`，一律 UNKNOWN）。客户端读 ResearchDesc.xml 的兜底保留。
- 部署覆盖文件 `prepare.no_core: true`：计划有核心也不开（配 `start_force_reason`，插件记 lc-overrides.log）。第 37 天第 4 次用它跳过提法列特核心。
- 核心日重开用完（第 38 天主控定）：有重开次数时每次尝试都开核心；第 3 次重开之后的最后一次尝试自动不开核心、按普通日打（`prepare.core_fallback`：部署跳过 `boss.toggle`，`day.start` 带 force 理由；`play day` 在核心日重开用完后不再退出码 2）。普通日规则不变。
- 提法列特核心日时间被锁（`TipherethBossBase.OnStageStart` -> `PlaySpeedSettingUI.BlockSetting`：暂停、调速都无效），`time.step` 的自动暂停不生效 -> `realtime.time_locked` 让 HybridLoop 这一天只跑纯实时（1 倍速）。
- 雇人（第 31 天修订，`prepare.waw_hire_cap`）：计划加班上限 ≥7 的黄昏日，雇人后 WAW+ 护甲件数 × 2 仍要 ≥ 主力 max(3,(N+1)/2)，否则少雇或不雇；`STAFF_TARGETS` 第 31–32 天保持 28。第 31 天部署按旧目标从 24 雇到 30 人，主力 15 要 8 件，只有 7 件，`day.start` 被拒。
- 快乐泰迪（`knowledge` 100002 `no_repeat_agent`，`HappyTeddy.OnEnterRoom`）：熔毁不派上一个对它工作的人（`realtime.LAST_WORKER`）。紫色黎明在场时日常派工全停（`workday.purple_dawn_alive`），人留给 `dawn_assign`。
- 熔毁选人（第 31 天修订，`realtime.handle_meltdowns`）：L1–2 只处理 ZAYIN/TETH 的熔毁（`melt_level_ok`）；排序先看死亡概率 ≤3%（`melt_safe`，workvalue），再看成功率 ≥30%，熔毁 6 级起 L4+ 优先，再同部门、成功率。第 29–30 天熔毁 L5 时 7 个熔毁全落在 L1–3 身上。
- 第 32 天第 1–2 次失败后的修订：
  - 镇压同一目标一组最多 5 人，6 秒内刚下过命令、还没进 SUPPRESS 状态的也算（`workday.fight_room`）。以前下一秒又派一组，10 名 L5 同时打一只稻草人。
  - 贪婪之王熔毁没有空闲的人时，正在镇压、HP ≥50% 的人也参加 `min_escape_pick`（游戏允许给 SUPPRESSING 的人派工）。第 2 次它的熔毁没人处理，t=184 出逃。
  - knowledge 有 `max_level` 的异想体（稻草人只给 W≤2）熔毁时 L1–2 照常可派（`melt_level_ok`）。
  - 304 前的"关键员工死亡就重开"：活着的 L5 ≥ `L5_SURPLUS`（7）时不再触发（第 32 天有 13 名 L5，死 1 名 L5 就重开，两次重开都用在这上面）。
  - 补做霍德 10 在 104 当天不启用（`hod10.NO_MAKEUP_ON`）。
- 老妇人 O-01-12（第 6 周目第 6 天，knowledge `enter_trap`，`OldLady.cs:50-87`、`OldLadySpecialBuf.cs`）：收容室没人时别处每完成一次工作计数器 −1；计数器 ≤0 时进门的人失控 30 秒（`AgentModel.IsCrazy` 为真，同房间的人会自动攻击他）、每 6 秒白 4–6。伊果瑞（L2）从耶索德走过去的路上计数器归零，进门失控，被梅森的黑伤武器自动打死。日常和熔毁都要求计数器 > 正在工作的人数 + 1（`knowledge.enter_trap_blocked`）。
- 第 33 天修订：
  - 紫色黎明前的停派改成"细流"（`workday.dawn_trickle`）：L2 槽差 `DAWN_MARGIN` 格时最多 `DAWN_TRICKLE`（2）人同时做日常，等级低的先派。熔毁槽只靠工作完成涨，全停时槽永远差几格，黎明不来（第 1 次 t=250–950 能源卡在 302）。
  - 风云法师 D-01-110（`FengYun.cs`）：设施里每死 10 人（员工和文职都算，处决弹除外）计数器 −1，不用对它工作也会自己出逃；考验杀文职，第 33 天两次都在没人对它工作的情况下出逃（t=1212、t=558）。出逃后有人在旁边时每 15 秒冷却 + 施法 6 秒，沿走廊冲锋抓面朝方向最近的一人，红 250（必死）并回 10% HP；冲锋中累计受伤 ≥100 会眩晕 6 秒。一组最多 8 人打（`FIGHT_GROUP_BY_META`）：第 1 次 5 人打约 100 秒死 3 名 L5，第 2 次 8 人 0 死。它每次出逃都让小红帽计数器 −1。
  - 104 日"连续两次非琥珀失败就停"的失败原因写进 `logs/play/run<N>-day<D>-fails.json`，按 PID 停掉 play 再跑也算数。
  - `Ctx.note` 同一句只记一次（任务日能源满后 day.end 每秒被拒一次）。
- 第 33 天抽取规则复查（plan.md 10.2，插件 `Rules.ExtractProblem` / `extract.choose`）：
  - 插件读 `knowledge.extract[id].fromDay`：late 级从那天起不再要 force；`extract.choose` 带 force 而可见候选里有不需要 force 的，拒绝并点名该选哪个；`state.story.reextractAvailable` 给出能否重抽。
  - 绝望骑士 O-01-73（`KnightOfDespair.cs:187-199`、`KnightOfDespairBuf.cs:21-29`）：工作结果"优"就给该员工上祝福（祝福后不能再派工），受祝福者当天死亡或恐慌——任何原因，包括考验和别的出逃——它就出逃。
  - 世界树 D-04-108（`Yggdrasil.cs:565-575,659-680`）：计数器 1；没人在做它时别处每做完 5 次 −1，别的异想体每出逃一次 30% −1；完成对它的工作也给做的人上祝福，当天满 5 人全部变树苗死亡。
  - 猩红黎明（`CircusDawn.cs:185-195`）每次"戏法"都让那只异想体 −1 并偷走 30% PE 箱，紫色正午（`OutterGodNoon.cs:94-101`）每次施法让本部门随机一只 −1：两者都是反复的，计数器 2 的也会被推到 0。
- 上层核心日（第 31 天核实，`MalkutBossBase`/`YesodBossBase.IsCleared`、`CreatureOverloadManager.CheckOrdealActivate`）：通关 = 能源满 + **熔毁 6**（不是 10），达成后游戏自己收工（`SefiraBossManager.OnFixedUpdate` -> OnClickNextDay），`Workday.stop` 核心日能源满后不收工、照常派工推熔毁；核心部门是 UP 层时 NOON 以上的考验不触发（不会有黄昏），黎明、正午照常（紫色正午预撤核心日也做）。核心部门的异想体不熔毁（`ActivateOverload` 跳过 `sefira == currentActivatedSefira`），员工被移出该部门（`prepare._assign` 不往核心部门分人）。流程不变：`play day` 部署时按计划 `boss.toggle`，失败照常 `day.restart`、3 次后退出码 2。
- 马库特核心的按钮重映射（`play/malkut.py`）：`SefiraBossManager.GetWorkId` 把按钮 1–4 换成打乱后的工作，开工、熔毁 1、3 级时重打乱，派工窗口按钮名是 "???"，熔毁 3 起派出的工作取消不了。`agent.work` 的 work 是按钮，返回的 `skill` 是实际工作（等于派完看收容室）。workday 把想做的实际工作换成按钮；不知道映射时，只有对所有还没对上号的工作都过风险门槛的派工才拿来"探"（各用一个没对上号的按钮），从 `skill` 记映射，对上 3 个推出第 4 个；熔毁等级一变就作废重探；其余派工先丢掉。详细日志 `MALKUT probe/drop`。
  - 第 33 天修订（`CreatureOverloadManager.ActivateOverload`：`OnOverloadActivated(level)` 在等级 +1 之前调用）：打乱发生在 state 的 meltdownLevel 升到 2、4 时（`malkut.RESHUFFLE_LEVELS`），只在这两级作废；其他等级沿用，返回不符时 observe 改正。熔毁剩余 ≤15 秒还没对上号的，照样按一个未知按钮派（`urgent`：超时必定计数器归零）；映射不全时 `probe_jobs` 用空闲 L2+ 对安全的异想体主动探，一轮对上 3 个按钮。
  - 第 6 周目第 24 天再改正：`SefiraBossManager.OnOverloadActivated` 在马库特核心时**每次**熔毁都 `RandomizeWorkId`（MalkutBossBase 在 1、3 级只是再打乱一次），实测 L2→L3 映射全变。现在每次等级上升都作废；熔毁槽差 3 格就满时停派日常工作留人（`malkut.reshuffle_soon`），打乱后立刻探，熔毁中的收容室也拿来探。第 24 天第 1 次就因为打乱后 60 秒只对上 2 个按钮，阴的熔毁紧急按错，阴阳出逃死 2 名 L5。
- 霍德核心减益（`HodBossBase`/`HodBossBuf`）：减基础属性（最低 10），熔毁 L0–1 −15，L1→2 时 −25，L3→4 时 −35（`CreatureOverloadManager.ActivateOverload` 先回调再升级；实测 L3 时 −25）。`AgentModel.*Level` 含这个减益，所以做到一半升档会让人掉等级：第 6 周目第 25 天第 1 次美惠（B2→B1）被血浴缸拉走、邵（B3→B2）被歌唱机塞进去。客户端在 L1、L3 用 `knowledge.hod_project` 按下一档属性判规则，当天 manage.state 带 full。
- 聂扎克核心（`NetzachBossBase`）：开工时 `SetRecoverBlockState(true)`，`AgentModel.RecoverHP/RecoverMental` 全部无效（子弹、主房间、异想体回复；精神子弹也打不醒恐慌），每次熔毁升级 `RecoverAll` 全员回满。通关 = 能源满 + 熔毁 6。`workday.recover_blocked` 当天不打回复子弹；派工本来就按当前 HP/SP 算风险，低血的人自然不派。
- 月光女神 D-01-105（`Piano.cs`）：洞察（W，按钮 2）被 `HasUniqueWorkSelect` 换成演奏（skill 7）。演奏结束员工 HP 减半，自律等级（含霍德核心减益）<3 精神清零恐慌，计数器必掉 1，当天第 3 次演奏归零。knowledge `avoid: ["W"]`（第 6 周目第 25 天两次让艾卡沙 W4→霍德减益后 W2 做 W 恐慌）。
- 打醒恐慌员工（`WorkerModel.TakeDamage`）：只有清醒员工的白伤会给恐慌员工加精神，红/黑/蓝照常扣血。`workday.wakes_panic` 只派武器全是白伤的人（第 25 天红/黑伤武器把恐慌的 L5 打死）。
- 格布拉 14（`hod10.MISSIONS[14]`，第 6 周目第 29 天起）：`Mission.cs` SUPPRESS_CREATURE，isGlobal、无失败条件，≤HE 的本体 HP 打到 0 算一次、可重复同一只，核心日不计数。复用霍德 10 的逼出逃打法（`hod10.pick_mission`：霍德 10 优先，其次 14）：目标 = 启用的 `HOD10` 里风险 ≤HE 的，打死回收容室后照样可再逼（不进 done），补做日有 1 只目标就启用。补做日熔毁到计划上限（`workday.makeup_over_cap`；第 29 天第 2 次按"上限且槽差 3 格"判，等在外的稻草人时升到 L7 来了猩红黄昏）或 `end_day_if_out` 的异想体在外时放弃，按平常收工；核心日不做。
- 熔毁 `min_escape_pick` 同损失时本部门的人先（第 6 周目第 29 天第 1 次：碧蓝新星 L6 熔毁派了躲在马库特收容室的马克西，实测第 2 次同样的派工走了约 58 秒、剩 0.2 秒才进门；第 1 次没赶上，`ExplodeOverload` 计数器归零，碧蓝新星出逃死 11 人）。熔毁超时 60 秒，跨部门走路可能就要这么久。
- 交接里的"尝试 N 次"= 插件 `plan.status.restartsToday` + 1（第 28 天手动重开后重跑写成了 1 次）。
- 零出逃（第 32 天第 3 次之后，第 33 天 104 起；`workday.escape_guard`/`escape_skip`/`escape_reject`）：
  - 零出逃日 = 当天计划任务是 104 且未完成（`ZERO_DAY_MISSIONS`），或覆盖 `work._zero_escape`。会出逃（codex `escapable`，惩戒鸟 `escape_harmless` 除外）且 WAW 以上或计数器上限 ≤2 的异想体日常一律不做；其余计数器归零会出逃或同样要命的（`knowledge.escape_risky`：能出逃或 `zero_harm` = 无名怪婴、魔弹射手、面壁女），这次工作让计数器归零的概率（`workvalue.zero_prob`：按属性必掉的够了 = 1，差一个 = 结果随机掉的概率）>2% 不做。
  - 小红帽雇佣兵监控（任何天）：它在收容室里、计数器 1 时（`RedHood.OnNotice`：别的异想体每出逃一次 −1，惩戒鸟、子单位、考验除外），停掉所有归零概率 >0 的 `escape_risky` 工作；计数器变化打印在 stdout。
  - 熔毁先后（`knowledge.MELT_PRIORITY`）：贪婪之王、小红帽、次元衍射变体、白雪公主的苹果、梦中的洋流、冰雪女皇、稻草人、无名怪婴、亡蝶、鲁道夫、宇宙碎片、炎雀；其余能引发出逃的按 `escape_loss`，不出逃的最后。能出逃的这些都改走 `min_escape_pick`（出逃概率 = 归零概率，计数器 2 时掉 1 不算出逃；空闲的人不够时可拉 HP ≥50% 的镇压者）。小红帽计数器 2/1 时，别的出逃的损失 +1/+3（`realtime.red_hood_extra`）；任务日能源满了也收不了工，贪婪之王的出逃损失不打折（`can_end`）。
  - 源码核实：冰雪女皇不出逃（codex escapable=false，熔毁超时只扣能源）；她的危险是吻（差 100%、普通 50%）：第一次给冰之碎片（1021），有碎片再被亲就冻住，下一个进门的人要按勇气等级 10–100% 决斗，输了两人都死 -> knowledge `forbid_gift`。次元衍射变体（`Wraith.cs`）除结果差外，工作超过 40 秒也掉 1（没算进 workvalue）。
  - 撤退/躲避地点（`workday.safe_room`）：先选员工**现在所在部门**里没敌人的收容室，再选本部门的（第 32 天第 3 次：在格布拉残血的人撤回聂扎克/霍德的收容室，路过提法列特主房间被小红帽一次杀 5 人）。回血（黄昏撤退、黄昏前回血）不去 WAW+ 出逃者所在和相邻部门（`workday.ADJ`）的主房间，改去收容室。
  - 104 日连续两次不是因为琥珀黄昏失败就不再重开，退出码 3（`play.__main__.hold_restarts`）。
  - 没有重开额度时失败条件只记录、不中止，打完这一天（以前会停在工作日半路，退出码 2）。
  - 紫色黎明（第 32 天第 4 次，两只自爆放出 4 只异想体、小红帽跟出，死 9 人）：黎明在熔毁等级 2 结束时出现（`CheckOrdealActivate` case 2），`workday.dawn_imminent`：等级 2、槽差 3 格满时停派日常工作，让人空下来；`dawn_want`：出现 20 秒后 HP 还 >50% 加 2 人，35 秒后还 >30% 再加 2 人（最多 7）。
  - 躲藏避开 WAW+ 出逃者：`safe_room` 的 danger 参数，本部门和所在部门在 `danger_sefiras` 里时先去相邻的安全部门的收容室。
  - 抽取：所选候选要 force 而没给 `--force-reason` 时不再重试到超时，返回 STUCK（退出码 3）。风云法师 D-01-110（`FengYun.cs`）：差必掉、普通 30% 掉，每死 10 人（含文职）掉 1，knowledge 设 no_work + meltdown_min_escape。
  - 死亡当场把 `agent.damage` 写进详细日志（`DEATH ...`）；插件的伤害记录在重开后清空。第 32 天第 1 次莱因哈特（B4、做棘刺公交）t≈88 死亡的死因因此查不到：`stop` 先判了失败，死亡没记、`death_causes` 没查（已修：`stop` 先 `_track`）。

- 樱下墓 O-04-100（第 6 周目第 17 天，`Sakura.cs`，knowledge 100059）：计数器 3，结果"优"在冷却结束时掉 1，做工作的人恐慌/精神 0 掉 1，只有献祭或取消吸引后的 Reset 才回满（每天开工重置）。归零时从没在工作、没恐慌的员工和文职里随机吸引最多 5 人走向它，第一个到的被吸进树里死亡，其余受白 15–18。第 14、16 天各死一名 L2：以前没有 counter 规则，掉计数器概率算成 0。现在 `counter GOOD 1.0` + `zero_harm`，按 P(优) 卡掉计数器门槛（计数器 3 时 ≤50%、2 时 ≤25%、1 时 ≤8%）。
- 血浴缸 T-05-51（第 6 周目第 19 天，`BloodBath.cs:47-66`，knowledge 100027）：勇气或自律 1 级（含加成的 fortitudeLevel/temperanceLevel）做完就被拉进浴缸死亡，手 +1；3 只手时进门就死。新雇的 L1 萨摩开工第一件做它死亡 -> `min_level R2 B2`（日常、熔毁都按 `agent_allowed`）。
- 大蘑菇 O-04-66（第 6 周目第 19 天核实，`YoungPrince.cs:172-279`，knowledge 100040）：计数器 2，结果差掉 1；连续第 3 次非洞察（W）工作掉 1 并重新计数（`seq_drop`）；同一员工做它一次 workStack +20、做别的一次 −20，到 100（净 5 次）被转化（`stack_kill`）。`realtime.DISPATCHED` 记当天派出、被接受的工作（`RealtimeLoop.on_result`，按返回的实际 skill），`realtime.work_blocked` 在日常派工和熔毁选人里拦"连续第 3 次非 W"和"同一人第 5 次"。oldWorkId 不在 ParamInit 里重置，跨天是否保留没核实，play 按每天从 0 数。
- 第 6 周目第 21 天（死 3 人）修订：
  - 老妇人：开工第一批全员 IDLE，`enter_trap_blocked` 数到的"正在工作"是 0，提法列特的新人奥嘉走到马库特时计数器已被同批完成的工作压到 0，失控后被同事打死。现在日常只派本部门的人，并把同一批其他派工数算进去（`enter_trap_blocked(extra=)`）。
  - 红舞鞋 O-04-08（`RedShoes.cs:50-70`）：计数器 1，普通 50%、差 70% 掉 1，归零附身一名自律 ≤2 的员工/文职。以前 knowledge 没有 counter，掉计数器概率算成 0：开工时浩做了一次 R，约 t=135 内维斯（L2，B1）被附身，打死米卡后被击杀队打死 -> `counter`、`zero_harm`。
  - 稻草人 t=125 出逃时没人对它工作：当时场上是猩红黎明（`CircusDawn.TrickSuccess` 让门口的异想体 −1，计数器 1 的稻草人直接出逃）。
- 第 6 周目第 12 天修订（L5 成长太慢）：
  - 抽取 HE 练级（`schedule.HE_TILT`、`story.he_gain`、`Day.he_bonus`/`want_bonus`）：team.json 记下 5 名候选的属性（`team_profile.cands`）；第 12–20 天放行的 HE 能给候选缺的属性出 ≥70%（`realtime.est_prob` 公式）的 +35；霍德 10 出逃者第 13 天起 +50（之前 +80）。
  - LOB（`prepare.deploy` 两轮雇人）：先雇到 `schedule.soft_staff_target`（max(里程碑 − 2, `staff_floor` = ceil(配额/`ENERGY_PER_AGENT` 25))，`ENERGY_QUOTA` 是每天配额表），剩下的 LOB 先给 5 名候选（`PRIORITY_CANDS`），再雇满；`hire_buffer` 按软目标留钱。
  - 紫色正午预撤（`noon_imminent`）只在会生成正午的日子（`schedule.ordeal_possible`：`OrdealGenInfo` 黎明第 6 天、正午第 11 天、黄昏第 21 天、午夜第 26 天起）。

### 输出
- stdout 只打印决策摘要。详细过程写在 `logs/play/run<N>-day<D>.log`。
- 抽取打分要用的队伍概况存在 `logs/play/team.json`，因为抽取阶段读不到员工。
- 抽取（plan.md 第 10 节）：只在没被拦的候选里按分选（late 级到天时插件已不拦，不带 force）；三个都被拦时先 `extract.reextract`（`reextractAvailable` 为真时），再按 `extract_risk.fallback_pick` 选期望损失最小的并自动带 force + reason。只有 `--pick` 了被拦的候选又没给 `--force-reason` 才返回 STUCK。
- 交接文件是 `logs/handoff/run<N>.md`，每天追加一段，格式固定：结果、死亡（谁、死于什么）、L3/L4/L5 人数、护甲和武器的等级分布、任务进度、加班、下一天的计划，以及已经做过的抽取和扩建。
- 命令结束时一定执行 `time.nopause on=false`。工作日中途异常退出时会先 `time.pause`，不会把游戏留在 3 倍速里继续跑。
- 熔毁选人看路程（第 31 天，`realtime.reachable`/`travel_s`）：按员工**现在所在**部门（passage → 部门，`workday.sef_of`）到收容室所在部门的跨部门数（`realtime.DEPT_ADJ` 最短路）估路程 = 8 + 24 × 跳数 秒（第 29 天马库特 → 提法列特 2 两跳走了 50–60 秒）。普通熔毁：倒计时 − 5 秒内走得到的排最前，其次死亡概率、成功率 ≥30%、熔毁 6 级起 L4+，再按跳数少、成功率高；`meltdown_min_escape` 的只在走得到的人里比期望损失（同损失按跳数）。都走不到时照旧派最好的。workday 的撤退/躲藏用同一张 `DEPT_ADJ`。
- 格布拉 15（第 31 天，`hod10.MISSIONS[15]`）：同霍德 10 / 格布拉 14 的逼出逃打法，只数风险 = WAW 的本体（`hod10.risk_ok`）。目标次元衍射变体（`knowledge.HOD10[100055]`）：结果差逼出逃，击杀队 = 穿 WAW 护甲的 L5 5 人、按白伤武器挑（`by_weapon`，它免疫红），300 秒超时。部署配武器、分队都只看今天任务的目标（`hod10.mission_metas`；格布拉 14 当天次元衍射变体出逃照常由普通战斗逻辑打）。梦中的洋流逼不出来（`Shark.OnReleaseWork` 只认自律 1 / 恐慌，霍德核心后新人属性 III）。
  - **任务计数每天开工清零**（`MissionManager.OnStageStart` -> `Mission.OnEnabled`：所有进行中任务 `condition.current = 0`；存档也只存 metadataId）：5 次必须同一天打完，"补做日"每天都是从 0 重来。核心抑制日完全不计数（`Mission.CheckConditions`：`IsAnyBossSessionActivated`）。
  - 慢工（第 33–34 天，`hod10.slow_drop/provokers`，`knowledge` 100055 的 `agent_drop: work_over 40`）：次元衍射变体工作时长 = 22 箱 / (0.35 × (1 + (4 + 工作速度)/100))，超过 40 秒（`Wraith.OnEnterRoom` 起计时）掉 1，加上结果差再掉 1。工作速度 ≈ 自律数值（`AgentModel.workSpeed` = 主属性 work + 称号 + 增益 + 部门能力；`temperanceStat` 只差 E.G.O 的 workProb/cubeSpeed）。不压属性雇的新人主属性 45，自律数值 53（+称号 6 +2），40.04 秒贴线、不算慢工；部署时 `prepare.hire_provokers` 用 `agent.hire B=2` 雇 3 名（2 级主属性 30–36，自律 ~36–38，约 43 秒），配 W 抗护甲，不派日常工作和熔毁，LOB 不加自律。不压到 1 级：血浴缸（自律 1 级做完被拉进去）。
  - 能源达标前就用慢工逼（只用慢工，日常派工照常；逼的工作也产能源），达标后停日常派工专心逼；计划上限那一级的熔毁槽留 `GAUGE_SPARE` 格（`provoke_ok`），用完就放弃收工（补做日）/ force 收工（任务日）。
- 熔毁不处理（CreatureModel.ExplodeOverload）：只扣 5×熔毁等级能源，计数器 >0 时直接清零（会出逃的就出逃），并清掉 ProbReductionValue。逼出逃任务（霍德 10、格布拉 14/15）击杀队就绪时，play 故意不处理目标的熔毁（realtime.handle_meltdowns skip_creatures）。第 6 周目第 32 天第 1 次：格布拉 15 靠结果差逼了 4 次，熔毁到 L8，槽满来了绿色午夜，8 人死亡 ；第 2 次 L7->L8、第 3 次 L6->L7 都来了琥珀黄昏 -> 任务日熔毁到计划上限（overtime_cap，没有时 L7）、没有目标在外时 play 放弃任务日（force day.end，workday.mission_midnight_guard）。
- 第 37 天前修订：
  - 研究名：插件 `research.options` 的 `name` 查本地化键 `Research_<id>`，这个键不存在，所以总是 `UNKNOWN`（第 18、32、36 天的 `[研究] UNKNOWN`；排序全落到"第一个"，第 36 天碰巧没选到兔子）。游戏自己的名字来自 `ResearchItemTypeInfo.GetDesc().name`，即 `ExternalData/xml/Language/ResearchDesc.xml`。客户端 `prepare.research_names()` 读这个文件按 id 补名（`name_research`），关键字也改成游戏里的真名（护盾子弹是「反…立场盾」、回复子弹「…治疗弹」、上限 120 是「…之美」）；避开项按顺序排：强化（雇用程序/强化治疗弹）< 干扰（减速弹）< 兔子。插件那边的修法是改用 `r.info.GetDesc().name`（没改，留给主控）。
  - 碧蓝新星出逃（`BlueStar.CheckNearWorkerEncounting`）：同一 passage 里 `temperanceLevel ≤2` **且** `prudenceLevel ≤3` 的人即死（管理须知写"或"）。knowledge 加 `suppress_min_level {"B": 3}`（插件 `agent.suppress` 同样拒绝）；日常 `no_work`、熔毁 `min_level B4 + min_stat B78` 本来就挡住低自律的人；不参战的人在 ALEPH 出逃时躲收容室。第 37 天部署时 38 人里没有自律 ≤2 的人（格布拉 15 的三名慢工 #52–54 已长到 B4/B3/B3）。
  - 第 37 天第 1 次失败（阴出逃，10 名 L5 死亡）：t=54 阴（提法列特 2）熔毁派了耶索德的梅森，他 60 秒没开工（`agent.damage` 没有工作伤害），t=114 `ExplodeOverload` 计数器归零，阴、阳一起出来。提法列特核心日提法列特 1/2 的员工全被移出，这两个部门的熔毁只能跨部门派人。修订：
    - `workday.melt_keepers`：没有本部门员工的部门各留 2 名（有 `meltdown_min_escape` 的异想体）/ 1 名留守，能处理该部门所有这类异想体（碧蓝新星要 W5 B5），不派日常工作，没有敌对单位在外时空闲就回那个部门的主房间；熔毁照常由 `handle_meltdowns` 挑（同部门最近）。日志 `KEEPER`。
    - `realtime.stale_handlers`：剩余 ≤15 秒、没人在里面工作、原处理人按现在位置估计走不到的熔毁，当成没人处理改派（stdout「改派」）。插件 `handledBy` 只看"有人以它为目标"。
    - 每 10 秒的状态行加 `melt=[(收容室, 剩余秒, 处理人, 计数器, cd)]`。
  - 第 37 天第 2 次失败（又是阴）：没有熔毁，t≈140–200 猩红黎明的小丑在提法列特 2（group@53）门口变戏法，阴计数器 2 -> 0，t=207 阴、阳出逃，t=258 一秒内死 7 名 L5。修订：`fight_order` 的护卫部门加上 `escape_loss ≥ 4`（阴、碧蓝新星）的异想体所在部门；留守任何时候都不派日常工作；knowledge `restart_if_out`（阴）：出来就判失败、`day.restart`（有额度时）。
- 第 38 天第 4 次（重开用完，按普通日打）：
  - **熔毁处理人进不了门的根因**：不是卡住，是路远。两次（第 37 天第 1 次梅森、第 38 天第 4 次帕克）都是耶索德的人被派去提法列特 2 左走廊的阴。`DEPT_ADJ` 把耶索德和提法列特 2 当相邻（估 32 秒），实际地图（`resources.assets` 里的地图 XML，`tools/build_mapgraph.py` -> `docs/wiki/mapgraph.json`）路线是耶索德部门 -> 电梯 -> 提法列特 1 主房间 -> 提法列特 1 部门 -> 提法列特 2 主房间 -> 提法列特 2 部门 -> 左走廊，每段都要横穿整个房间，约 160 格；实测 L5 走路约 4.1 格/秒（`MovableObjectNode` 电梯只停 0.5 秒），估 50 秒以上。60 秒到时人还在 group@52（提法列特 2 部门）。`ManageCreatureAgentCommand.Execute` 只要还在走就一直是 MANAGE；目标出逃后 `AgentModel.ProcessAction` StopAction -> IDLE。插件 `handledBy` 只看 `agent.target == creature`。
  - 修订：`realtime.travel_s` 按 mapgraph 最短路（员工 passage + x -> 收容室走廊节点；收容室位置 workday 跨天存 `logs/play/rooms-run<N>.json`，没见过的取本部门最远的）；`stale_handlers` 盯 MANAGE 的处理人：8 秒没走近 = 卡住，`work.cancel` 后改派（被取消的人 30 秒内不派熔毁）；剩余路程 > 倒计时 + 2 秒 = 赶不到，只有收容室已知、且有空闲的人赶得到时才换（第一版没有这两条限制，t=413–460 碧蓝新星的熔毁连换 5 人，最后超时出逃）。日志 `MELT-WALK` / `MELT-CANCEL`。
  - 阴阳（`Yin.cs`、`Yang.cs`、`YinAndYangDragonCollider.cs`）：阴黑伤免疫，光环黑 25/3 秒、每 60 秒激光黑 100；打倒一只 30 秒后满血复活并走向共同目的地；两只同一 passage、相距 ≤5 就合体 -> 龙飞过，碰到的员工 hp = maxHp − hp（满血即死），收容中的计数器 c -> max − c。阳挨打把伤害按白伤反弹给出手的人、每 3 秒给身边单位回 20 HP/SP。knowledge 两只都 `no_suppress`。第 38 天 t≈434 两只在 group@7 合体，死 1 人。
  - 碧蓝新星（`BlueStar.cs`）出逃后每 5–8 秒对全设施员工白伤 15–20（谨慎 ≥15 免疫），恐慌的人进死亡动画。第 38 天 t=467 出逃时员工精神都低、子弹用完，50 秒死 13 名 L5（19 -> 6）。

- 第 7 周目计划（2026-12-14，plan.md 第 11 节，源码核实）：
  - **新游戏保留**：任务（含核心）、研究、E.G.O 仓库、观察/PE 箱都在全局存档，`InitStoryMode` 不清（file:line 表在 plan.md 11.1）。核心奖励都是运行时查 `MissionManager` 算的，跟着保留。
  - **抽取生成**：`resources.assets` 里的 `xml/CreatureGenInfo` 给每天（XML day = 显示天 −1，`CalculateDay` 人数超预期时 +1）三扇门各一组风险等级概率；`CreatureGenerateDoor.SetCreature` 先按概率抽等级，再从设施里没有、没出现过的同等级里均匀挑（`ActivateStateList.GetRandomCreature`）。ALEPH 概率 >0 的显示天：13、18、23、28、33、36–38、41–43。抽到的进当天扩建的部门。
  - **格布拉 703**：任务 XML `SUPPRESS_CREATURE_BY_KIND ≥3` + `CREATURE_LEVEL same 5`，isGlobal，无失败条件（`Mission.cs:489-558` 计数）。
  - **沉默乐团**（`SilentOrchestra.cs`）：冷却结束时状态 ≤GOOD 或 ≥BAD 都 −1（`CreatureFeelingState` NONE/GOOD/NORM/BAD）；出逃 6 秒后在本部门走廊中点现身不动；每个乐章换防御（XML defense 1–5：苍、黑、白、红各 ×2 其余 0，终章全 0）；乐章 4 开始 `OnFinale` 清空当天能源；终章杀全设施恐慌者后 `ForcelyReturn`（HP>0，不计数）。伤害 XML specialDamage 白 30–40/30–40/40–50/40–50/50–60，按圈系数 `dmgAry`。
  - **CENSORED**（`Censored.cs`）：工作 4（压迫 P，`WorkTypes` 1R/2W/3B/4P）被 `HasUniqueCommandAction` 换成 V 轮盘；L≤4 进门精神清零恐慌；`CensoredCreatureBase.CheckNear` 看见它的 L≤4 员工精神清零恐慌、文职全恐慌。knowledge 新字段 `min_agent_level` / `suppress_min_agent_level`（员工等级下限，`agent_allowed` / `can_suppress`）。
  - `hod10.MISSIONS[703]`（`shared_teams`）、`knowledge.HOD10` 新字段：`early_only`（能源达标前才逼）、`mixed`（击杀队按武器伤害类型轮流挑，`hod10.mixed_pick`）、`facility_sp`（放之前全设施精神比例，`hod10.facility_ready`）。`hod10.active` 数种类时也按任务的风险范围（703 只数 ALEPH）。
  - `story.aleph_reroll`：`Day.aleph_hunt` 的日子三个候选里没有 703 目标就用二次提取。
  - `schedule.mission_open`：`mission.list all=true` 里状态 `remain`（还没领）的任务按"推进不了"处理（704 在 703 完成前）。插件 `Rules.TodayCap` 仍按 `MissionDone` 判，没改。

## 结构化 trace（事后回溯，`client/lobotomy_ctl/trace.py`）

play 每天在 `.log` 旁边再写一个 `logs/play/run<N>-day<D>.trace.jsonl`。每行一个 JSON 事件，公共字段：`w` 墙钟（epoch 秒）、`t` 游戏时间（最近一次 `manage.state` 的 playTime；插件事件用插件自己的时间）、`a` 今天第几次尝试（= 插件 restartsToday + 1）、`k` 类型。`LC_TRACE=0` 关掉。

- `call`：每次 Client 调用：命令 `c`、参数 `p`、完整结果 `r` 或错误 `e`、耗时 `ms`。钩子在 `Client.call`（`Client.tracer`，`Ctx` 装上），所以 `ctx.call`、`RealtimeLoop`、`handle_meltdowns` 直接用 `c.call` 的都算。`batch` 只记非快照的子命令（`sub=[{c,a,r|e}]`）。
- `snap`：只读状态（`manage.state`、`work.matrix`、`camera.get`、`state`、`phase`、`plan.status`、`equip.list`、`mission.list`、`map.passages`…）按"命令 + 参数"分流记，不额外调用。内容先规范化：带 `id` 的对象列表变成 `{"@L": 键顺序, "@I": {键: 对象}}`（键 = id，有 `kind` 时 `kind:id`，敌对单位里员工和考验单位 id 会撞），再记和上一份的差异 `d = [[路径, 新值] | [路径]]`。每个流的第一份、每 400 份（`KEYFRAME`）、换尝试、新进程都写完整的 `full`。内容没变不写；`manage.state` 只有坐标/HP/SP/计时这类易变字段变化且距上一份不到 0.5 游戏秒时也不写（HybridLoop 等暂停时每 30 毫秒读一次）。写下来的每一份都能原样还原。
- `pev`：插件事件（下面）。`ev` 是类型，`s` 是插件序号。
- `text`：`ctx.log` 的文本行 `m`（`.log` 照写）。
- 决策记录（`ctx.trace(kind, ...)`、`trace.emit(client, kind, ...)`）：`work`（日常派工：员工、异想体、工作、成功率、`workvalue.evaluate` 的期望）、`rejects`（pick_work 拒掉的 (员工, 异想体, 工作, 成功率, 原因)，变了才记）、`melt_pick`（每个待处理熔毁：选中的人/工作、前 6 名候选的打分元组 (走得到, 安全, 成功率≥30%, 高熔毁 L4+, −路程档, 成功率)、被跳过的人和原因；贪婪之王走 `min_escape` 记整个 pick）、`melt_rescue`（卡住/赶不到改派）、`attempt`、`workday_end`、`restart`。

体积：第 7 周目提法列特核心日实测 `manage.state` 完整一份 29 KB，0.5 秒一轮的差异平均 1.8 KB，加上 work.matrix/camera 约 2.2 KB 一轮，记录开销约 2 ms/份。一天（20 分钟墙钟、战斗中的伤害事件）估计 5–20 MB；gzip 压缩比实测 7.6 倍。`python -m lobotomy_ctl.trace <文件> gzip` 压成 `.jsonl.gz`，查询照样能读。

### 插件事件（`events.drain`，`mod/LobotomyController/EventLog.cs`）

只读记录，不改游戏状态。`RealtimeLoop.snapshot` 把 `events.drain since=<seq>` 拼进每轮读状态的同一个 batch（不多一次往返），第一次 `since=-1` 只取当前位置（之前的事件属于上一个客户端进程）。插件没有这个命令（旧版本，下一次重启游戏才加载）时 batch 里那一项报 `unknown command`，客户端关掉拉取，其余照常。缓冲 20000 条，满了丢最旧的（drain 返回 `dropped`）。

| ev | 来源 | 字段 |
|---|---|---|
| `qliphoth` | Harmony `CreatureModel.Sub/AddQliphothCounter` | creature、from、to、max、`why`（调用栈里最近 3 个游戏方法，用 `<` 连接，最近的在前）、工作中时 agent 和 feeling |
| `melt_start` / `melt_end` | `ActivateOverload` / `ExplodeOverload`（how=explode）/ `CancelOverload`（how=worked，开工时调用）/ 每帧比对（how=cleared：出逃、计数器归零） | creature、level、seconds |
| `escape` / `return` | 每帧比对 `IsEscaped()` | creature、qliphoth、hp |
| `work_start` / `work_end` | 每帧比对 `currentSkill` | creature、agent、skill、success/max（成功箱数）、feeling（结果） |
| `dmg` / `death` | `DamageLog`（`WorkerModel.TakeDamage/TakeMentalDamage/Die`） | agent、src、srcKind、dtype、hp、sp（扣掉的量） |
| `panic` / `panic_end` | 每帧比对 | agent、sp、hp、passage、lastHitBy |
| `officer_death` | 每帧比对 | officer、sefira、passage、alive |
| `emergency` / `melt_level` | 每帧比对 | from、to |
| `ordeal_start` / `ordeal_end` | 每帧比对（只数还有活单位的考验） | name、level、units |
| `reset` | PlayTime 倒退或新开工作日 | day |

### 查询：`python -m lobotomy_ctl.trace <文件|天数|run7-day33> <子命令>`

默认只看最后一次尝试，`-a N` 指定、`-a all` 全部；`--from/--to` 按游戏时间截取。

- `summary`：每次尝试的时间范围、事件计数、死亡（时间、死因）、结局。
- `agent <id|名字>`：位置/状态/目标（`c12` 工作对象，`#12` 镇压对象的 instanceId）变化，只有 HP/SP 变时每 5 秒合并一行，插件伤害同来源 1 秒内合并（`dmg R hp-12.0 sp-0.0 x2 <- 来源(种类)`），死亡/恐慌，给他下的命令（`> agent.move ...`），提到他的文本（`a12`、`[3, 12]`、名字）和决策。
- `creature <id|名字|编号>`：计数器（插件事件带原因）、熔毁开始/结束、出逃/回收、HP、工作中的人、处理人，相关命令和文本。
- `deaths [--window 30]`：每个死者死前 N 秒的员工时间线。
- `at <t> [--json]`：那一刻的全设施快照（从差异还原：员工、非常态异想体、敌对单位、熔毁、警告）和最近 5 秒的插件事件。
- `events [--kind call,text,pev.qliphoth,melt_pick,...] [--grep 正则] [--full] [-n N]`：过滤事件，一行一条。

## 703 三只 ALEPH 的机制补充（第 8 周目第 33 天两次失败后核实，2026-12-15）

- **武器列几条伤害不等于一下全打出**：默认脚本只用 `damageInfos[0]`，个别武器按概率选段（各 `*Weapon.cs` 的 `OnAttackStart`）。逐件列在 `hod10.SWING_HITS`，实测挥击间隔在 `SWING_S`。CENSORED 武器 90% 只打最后两条（黑 7–11），对碧蓝新星每秒约 12，不是旧算法的 45.6。全部 trace 的镇压 HP 实掉 / 估计 = 26771/27836 = 0.96，第 33 天沉默乐团 2603/2611。
- **沉默乐团时间线**（`SilentOrchestra.cs`，出逃时刻 = 0，两次实测一致）：6 秒现身在本部门主房间中央，不动；乐章 1（只吃苍）6–32，乐章 2（黑）32–48，乐章 3（白）48–62，乐章 4（红）62–87 且一进入就清空当天能源；87 秒终章无敌，杀掉当时正在恐慌的所有人；约 104 秒回收容室，满血、计数器 2，可以再放。每乐章只有一种颜色有效且 ×2。约每 5 秒一次白伤，只打半径内（乐章 1 约 7.5 个地图单位）。
- **主房间回复**（`Sefira.cs:560-665`）：每 10 秒一次；房间里有出逃者时计时减半、**不是停**（研究 `_recoverUpgrade`）。第 8 周目实测每次约 25 精神，有沉默乐团在屋里时 20 秒一次；走廊 6–12；**收容室（`@creature`）不回**，躲在里面的人永远恢复不了。
- **碧蓝新星怎么掉计数器**：只有做它的人谨慎 ≤4（或做满 60 秒，那会死人）。全员谨慎 5 时没人放得出来，要雇一个谨慎 4、自律 5 的新人。
- **走路中的人被派工会绕路**：`ManageCreatureAgentCommand.Execute` 只在 `!movableNode.IsMoving()` 时寻路，`SetAgentCommand` 不停掉上一条命令留下的路。第 35 天 18 号被派去做沉默乐团熔毁时，先走完去正午那只的路（提法列特 2 主房间）才折回。`agent.move`（`StopAction` + 待命移动）会在下一帧重新寻路，所以熔毁派工先 `agent.move` 到那间收容室，下一轮再 `agent.work`（`workday._redirect`，日志 `MELT-REDIRECT`）。

## 恐惧伤害（AgentModel.HorrorDamage；第 8 周目第 29 天事故后核实，2026-12-15）

- 触发两处：每次开工进门（`UseSkill.cs:202、213-219`，工具除外）；异想体出逃后，每名员工第一次和它在同一条走廊（`CreatureModel.cs:690-708`、`CensoredCreatureBase.CheckNear:206-243`，`encounteredWorker` 回收容室后清空，再出逃重新算）。
- 扣 `int(最大精神 × 百分比)`（`AgentModel.cs:2337-2395`）。一般按"风险等级 − 员工等级"：≤0 不扣，1 扣 10%，2 扣 30%，3 扣 60%，≥4 扣 100%。CENSORED：L5 扣 60%，L≤4 扣 100%（进门还会被直接清零恐慌，`Censored.cs:126-135`）；它的子体：L5 30%、L4 60%、L≤3 100%。100015：L5 10%，其余 100%。
- **不减伤**：走 `TakeDamageWithoutEffect`（`WorkerModel.cs:405-460`），基类是空函数，不乘护甲白抗和等级差。第 24–29 天 trace 里 16 次进门逐次吻合：122→49、107→43、128→52、88→36。
- CENSORED 武器回复所受精神伤害的 40%（`CensoredWeapon.cs:80-106`），127→81.4；恐慌判定在回复之前，精神 ≤60% 时照样恐慌。
- CENSORED 的收工结算（`Censored.OnReleaseWork:137-148`）：精神 ≤0 掉 1、结果差再掉 1。恐慌会让工作以"差"结束，所以一次恐慌 = 掉 2 = 从满计数器直接出逃。第 29 天 t=262：68/127 的人进门恐慌，计数器 2→0。
- 代码：`workvalue.horror_damage / entry_panic / horror_fight_ok`。`evaluate` 先扣进门伤害再算恐慌、剩余精神；进门就恐慌的在日常、熔毁、逼出逃（CENSORED 的 `provoke_panic` 除外）里一律不派。熔毁优先派做完后预期还剩 ≥10% 精神的人，没有才派剩得更少但仍 >0 的，再没有就不派。
- 对装备的含义（满精神 127、W 工作成功率 68%）：B 系数 0.4 的护甲（月光、新星之声）中途恐慌 ≤0.4%；B 0.6 约 31%；B 0.7 约 60%；HE 护甲 ≥85%。
- 镇压 CENSORED：没照过面的人精神要 ≥80%（60% + 20% 余量）才派；703 放它之前击杀队 3/4 以上的人精神 ≥95%（`hod10.team_ready`）。
- 放 CENSORED 没有不恐慌的办法：它出逃时做它的人就在同一间，刚扣过 60% 又挨一次 60%。最好等它熔毁超时自己出来（`melt_skip`）；靠派工逼时只派最高属性是 R/B 的人（W 恐慌自杀、P 恐慌开收容室），一次工作掉 2。

## 703 实测（第 8 周目第 36 天，两次尝试的 trace，2026-12-15）

- **CENSORED 的子体**：`kind="child"`、metaId 0、300 HP、R0.8 W1.2 B0.5 P1，近战黑 13–16，每人第一次照面扣 30% 精神；本体死后子体不会消失、站在原地打路过的人。第 1 次尝试 703 已 3/3，之后 5 人死于两只没人打的子体。现在 `_front_kids` 清完才开日常派工。
- **沉默乐团**（2000 HP）：出逃后 10–35 秒每秒只掉约 12，35–50 秒（第三、四乐章前后）每秒 80–100，约 60 秒死；估计 52 秒。两次都没死人，全队精神损失：M2 约 90、M3 95–192，单人最多 30。
- **碧蓝新星**（2200 HP）：落点 group@32 / group@24，首伤在出逃后 16–25 秒，65–67 秒死；估计 72–76 秒。
- **CENSORED**（1500 HP）：估计 37 秒，实际 190 秒（集合在主房间，吃恐惧后全队撤，回满一次）和 105 秒（改在收容室外走廊集合）。估计没算恐惧后的撤退和轮换，按 100 秒以上算。
- 放 CENSORED 的人恐慌后，同走廊里自己人的范围攻击会打到他（第 2 次尝试 5 秒内死，伤害大半来自自己人）。

## 紫色午夜实测（第 8 周目第 37 天第 3 次，704，2026-12-15）

- 26 人（L5，HE 以上护甲）从 t=710 打到 t=1268：红龛 204 秒、苍龛 262 秒、黑龛 83 秒打掉三成，白龛被分队打掉两成半；死 15 人（另有 1 人在正午死）。有效输出时间只占约 25%。
- **掉档触手（AttackNear）**：HP 跌破 70/40/10% 时走廊两端各开一扇门，朝走廊里打；掉档后 7.5–9.5 秒落地，走廊端点外约 21 单位还会中，两扇门能都中（黑每下 36–48 血 + 同样的精神）。落点固定是自己所在走廊的两端（`OutterGodMidnight.AttackNear` 取 x 最小和最大的节点），不看人多不多。
- **随机触手**：每座每 25–30 秒一次，位置在整张地图的范围里均匀随机（`RandomAttack`），不瞄准人。实际落在人身上：白 88 人次（每次约 42 精神，扇形很大，一次最多 20 人），红 9 人次（约 48 血），黑 3 人次。白龛留着，精神会被一轮轮打空。
- **苍眼**：在它下面每秒 8–14 血，被打的人走得很慢（7 秒约 3 单位），叫回来后要按挨 7–8 下算。
- 那 11 人同时死的经过：t=1259.7 黑龛掉档，命令撤离；t=1262.5 随机白触手打中整队（精神剩 26–98，1 人恐慌）；t=1265–1267 撤出去的人被派回走廊镇压恐慌的人；t=1267.7–1268.8 黑触手两下落地。

## 提法列特核心 505 的齐射（第 8 周目第 38 天前重写，2026-12-15）

- 第 7 周目的 505 失败原因（trace 复查）：第 37 天第 2 次 = 大鸟吃人 + 沉默乐团乐章 4 清空能源被误判"开工没产能"（`energy_stuck` 已修）；第 3 次、第 8 周目第 37 天第 2 次 = 槽 8–10 时同一批派出 6 份日常，路上的工作把 L8 槽顶满，齐射刚开始准备绿色午夜就出来；第 38 天 4 次 = 尸山、大鸟。过关的那次（第 37 天第 1 次，紫色）70 秒死 6 人，都是午夜出现后在走廊、主房间里的人。大鸟、尸山第 8 周目没有收。
- 熔毁槽只在进门那一刻涨（`UseSkill.OnEnterRoom`），**人已经站在收容室里时开工 0.1–0.8 秒就涨**（两份 trace 里 50 多次实测；跨部门派工中位数 17–21 秒）。所以 L8 日常只开到槽差 1 格（`midnight.push_room`，路上的也算），再让 14+3 人各进一只异想体的收容室站好（`workday._burst`、`self.stage`），站够了同一批开工：第一个触发午夜，其余 1–2 秒推满 L9 -> L10，5 秒后过关。午夜什么颜色都不用处理。
- 结果不结算，所以齐射派工（`pick_work(burst=True)`）不管计数器、`no_work`、全设施精神下限；第 38 天设施 27 只非工具异想体里约 19–21 只能站。
- `OutterGodMidnight_P` 的眼睛只去横向走廊中心（`GetPassages` 只收 HORIZONTAL、排除 HUBSHORT），红/白/黑触手是整张地图随机点、工作中的人免疫（`CheckCollision`：`currentSkill == null`）。
- 过关不看能源：能源没满就到 L10 也是 `ended`（以前会判"工作日意外结束" -> `day.restart`）。

## 704 的伤害来源、子弹和兔子规约（2026-12-15）

- 第 8 周目第 37 天第 3 次紫色（t=704–1268，26–27 人）按来源：苍眼 539 下、4752 HP、死 2；白触手 89 人次、每次 36–40 精神、没有直接打死人；红 9 人次、平均 47 HP、死 2（其中 1 人是掉档）；黑随机 3 人次；黑掉档 1 次 23 下、12 人挨打、死 11。
- 贴身输出：红龛每秒约 60（估计 DPS 94），苍龛约 100（估计 120）。每次掉档停手红约 30 秒、苍约 60 秒（18 人掉到半血，回血）。
- **子弹上限**不是 5：`GlobalBulletManager` = 当天熔毁槽上限（第 37 天 13、第 41 天 14）+ 赫塞德文职存活加成 0–3，提法列特核心后 +30%。`manage.state.bullets` 第 37 天 16/16。
- **兔子规约**（`Rabbit/RabbitProtocolWindow.cs`、`RabbitManager.cs`）：研究 `rabbit_protocol` 已有。按钮 `InGameUI/RabbitProtocolWindow/Canvas/RabbitProtocolInput`（工作日实测在、可点），开窗后 `SefiraList/SefiraSlot`、`(1)`…`(9)` = 马库特、耶索德、聂扎克、霍德、提法列特（两个一起，算 2）、赫塞德、格布拉、侯克玛、比纳、科特尔，`Confirm` 确认；用 `ui.click`。一天一次，最多选 4，每个扣当前能源 25%；选 1–2 个时每部门 4 队，3–4 个时 2 队；每队 4 只。部门要 ≥4 级。叫的瞬间该部门走廊里所有员工和它的文职 `Panic()`。点击流程第 8 周目第 39 天实测走通（见下）。
- Da Capo 武器（`OrchestraWeapon`）：一次挥击 60% 打 5 下第一段、40% 后三段各一下，期望约 34，不是四段之和 55。
- **兔子实测**（第 8 周目第 39 天 t=126，熔毁 L3，霍德，`midnight.RabbitTest`）：清场 8 秒；打开、选霍德、核对 `1/4`、确认四步都成功；能源 528 -> 396（正好 25%）；16 只当场就位，3 秒后第一名文职死，约 20 秒杀完该部门 10 名文职；共停留 47 秒，最后一个目标死后约 23 秒才离场。没有员工恐慌或被兔子打伤，收容中的异想体不受影响（`IsAttackTargetable` 只在 ESCAPE 时为真），没有计数器因它下降（同期惩戒鸟 1->0 发生在炎雀开工的同一时刻，是它自己的 20% 规则）。
- 兔子离没离场看 `reflect.get path=RabbitManager.instance._rabbitSquads.Count`（只读）：0 = 走了或全死了。没走之前进去的人出不来、会挨打，`Fight704._rabbits` 以它为准才把部门还给人。
- 绿色黄昏会让核心日的熔毁槽停 4 分钟以上（全员去打工厂，停派日常），`core_stalled` 黄昏在场时上限 900 秒（第 38 天第 1 次 0 死被误重开）。

## 切瑟德核心 805（源码核实，2026-12-15）

- `ChesedBossBase.IsCleared`：能源 ≥ 需求 且 `QliphothOverloadLevel` ≥ 8，每帧检查；过关后 `SefiraBossManager.OnFixedUpdate` 直接走 `ClearAction`，不用收工。
- ×5 在 `ChesedBossBuf.OnTakeDamage`（员工、文职都有），按伤害类型查 `currentDamageMultiplied`。`manage.state` 的 `combat.defense` 不含它。恐惧伤害走 `TakeDamageWithoutEffect`，不乘。
- 读法：`reflect.get path=SefiraBossManager.Instance.CurrentBossBase.currentDamageMultiplied depth=1`（只读）。
- 重掷在 `OnOverloadActivated`，时刻 = 槽满；L2、L5 的槽满各加一种（1 -> 2 -> 3 种）。只有一种时不重复上一种，也不出苍白。
- 熔毁抽的是核心没过的部门，后期过关的部门多，每次熔毁的只数少。

## 兔子规约封门（第 8 周目第 41 天开工前核实，2026-12-15；`Fight704.blocked / guard / _turn_back`）

- **只拦往外走的**：`RabbitSquadData.teleports` 把部门边上的节点设成传送门（`MapNode.SetTeleport`，按走的方向触发），往外走的人被传回部门里面；从外面走进来没人拦。所以路过也会被封在里面挨打。
- **耶索德、提法列特、格布拉、赫塞德是必经之路**（mapgraph 去掉该部门后不连通）：耶索德封门时马库特/霍德/聂扎克和其余部门断开，提法列特上下断开，格布拉断开比纳，赫塞德断开侯克玛。离线推演里旧代码在叫耶索德时几十人次走进兔子堆。
- 兔子行动的走廊 = `MapGraph.rabbitTeamGroupTable`（`midnight.RABBIT_AREA`），不含电梯间和收容室；提法列特 1、2 是同一张表，8 队一起打。收容室里的人和正在工作的人不受影响，出门才挨打。
- 兔子对四抗全 0.6、150 HP、150 精神；掉档触手也打兔子（`OutterGodMidnightAttack.CheckCollision`），红龛两次掉档就死，所以不叫兔子打红龛。兔子自己也分红白黑苍，打同色神龛是给它回血。
- 能源有上限（`EnergyModel.AddEnergy` 封顶到当天配额），叫两个部门后最多剩一半，打赢午夜补配额的 25%（`OrdealBase.ordealRewards`），收工前还要再做约 20 次工作。

## 格布拉核心 705 红雾（源码核实，2026-12-15）

- `manage.state.hostiles` 里她是 `kind=boss`（`SefiraBossCreatureModel`，metaId 400001，HP 3000，ALEPH），`defense` 随阶段变。`agent.suppress kind=boss` 走普通镇压。
- 只读状态：`reflect.get path=SefiraBossManager.Instance.CurrentBossBase.model.script depth=1` 的 `_phase`（P1–P4、END）和 `_currentAction`（`<GreedyTelepeort>` 等类名）；`....damageCalculator.curCumlatiedDamage` 是离大招的累计伤害（到 1000 清零，溢出不留）；`...._currentAction._isGroggy`；P4 追的人 `...._currentAction.targetAgent.instanceId`。
- `GetNextAction`：P1–P3 走廊里没人时只在当前走廊里走动或发呆。P4 的 `ChaseAction` 只挑 `GetState() != MANAGE` 的员工，优先不在她走廊里的，收容室也算；追完（或 20 秒取消）进 20 秒 `GeburahIdle(isGroggy)`。没人可追时不喘。
- 冲锋名单（`GreedyTelepeort.ParamInit`）= HORIZONTAL + SEFIRA，不含电梯口（HUBSHORT）和 DEPARTMENT。落点 = 随机一个开放部门的主房间，不含格布拉和她现在所在的部门。
- 护盾子弹（`BarrierBuf`，50、15 秒）：伤害（算完护甲）< 50 时全挡，**≥ 50 时护盾碎掉、伤害一点不减**（`UseBarrier` 先清零再相减）。HP / 精神子弹各 +25（研究升级后 +40）。
- P2→P3 换阶段 `DacapoMimicriThrow`：面朝方向红 300、背后白 300 各一发，速度 20、飞 10 秒，沿水平线穿过所有走廊；枪 `BloodyTreeThrow`（P2、P3，黑 100）同样。
- 核心打完的瞬间还在恐慌的人会被结算判死（`AgentManager.OnStageEnd`；第 44 天尼克尔）。
- `IsCleared` = 阶段 END，和能源、熔毁无关。兔子规约按当前能源扣百分比，能源 0 时不扣。
- 她是 ALEPH：HE 护甲挨打 ×1.2，TETH ×1.5，WAW 以上 ×1。
- **P3 出手**（源码 + 第 45 天 trace）：走廊里有人才出手，每次朝向随机。枪冷却好时 枪 30% / 糯米团 30% / 长喙 40%，冷却中 糯米团 30% / 长喙 70%；枪的间隔 8–12 秒。起手到打中：长喙 1.1 秒（正面 10 格苍 50–70%，背后 0），枪 1.2 秒，糯米团 0.7 秒眩晕、2.9 秒起黑 100 加约 10 下黑 10（±6）。出手后停 1–2 秒。没人时每 3–5 秒有 20% 换地方站。
- **员工走最短路，会从她的走廊里穿过去**；挥击没收完（`remainDelay` > 0）不能移动。
- **兔子对红雾**：P2 8 队（提法列特）约 33/秒，4 队接敌后约 78/秒；P3 4 队约 40 秒 1200。目标没了 10 秒后离场。P4 的四抗合计 6.0（P3 是 2.4）：4 队 8 秒打掉 900。
- **P4 的追人**（`FourthPhase`、`ChaseAction`，源码）：走廊里没人时 追人 40% / 冲锋（`GreedyThrow`，6–9 条横向走廊 + 一个主房间）30% / 发呆 30%。追人移速 ×4，跑动时砍前 3 后 1，到 3 格内出手 ±10，随机类型 90–110，然后喘 20 秒；20 秒追不到也喘。只挑不在工作的人，收容室里的也算。

## 侯克玛核心 1005、任务 1004（源码核实，2026-12-15）

- `ChokhmahBossBase.IsCleared` = 能源 ≥ 配额 且 `_qliphothClear`；后者在 `OnOverloadActivated(currentLevel >= 10)` 置真，`currentLevel` 是升级前的等级，所以要把 L10 那一槽推满。
- 暂停惩罚只挂在 `PlaySpeedSettingUI` 的暂停按钮和空格上（`TIMESTOP_PAUSE` -> `OnTryTimePause`），第 n 次抽 n 人，各 50% 死亡或恐慌。别的 PAUSECALL（兔子窗口、异想体信息）不算。
- 调速全天被挡（`SPEEDMULTIPLIER`）：L1–L5 是 1 倍速，L6、7、8、9、10 槽满时强制 1.5、1.7、1.9、2.1、2.5 倍。
- **核心日只判 DESTROY_CORE 类任务**（`Mission.CheckConditions`），别的任务当天都不计。
- 员工属性升级上限 `StatUI.MaxStatLevel`：侯克玛核心完成前 5 级（85–91），完成后 6 级（110–129）；基础属性上限也从 100 变成 130。
- 正义经验（员工正义 V 级）= 成功箱数 × 0.2 × 等级系数（ALEPH 1、WAW 0.8、HE 0.6、TETH 0.4、ZAYIN 0.2）× 研究加成。

### 午夜战斗实测（第 8 周目第 41 天，play/midnight.py）

- **紫色触手**：传送门是场景根物体 `OutterGodMidnightAttack_{R,W,B,P}(Clone)`，位置、朝向用 `reflect.get path=UnityEngine.SceneManagement.SceneManager.GetActiveScene.GetRootGameObjects[i].transform.position`（`.eulerAngles`、`.localScale`）读。触手是从门口沿朝向（`localScale.x` 为负就反向）伸出去的带子，长约 55、半宽约 8，不分走廊墙壁；开门后 8–14 秒打，一条能连打两下，满血的人挤在一间房里会一次全死（一次 8 人）。在收容室里做工作的人不挨打。`PortalWatch` / `dodge`：开着的 268 秒里 19 人 0 死，2 人次挨打（都是走进带子的，之后派人也避开带子）。
- **兔子对神龛**：白 41 DPS、黑 43 DPS（每队自己越死越少，越打越慢）；黑那队 95 秒打掉 3800 后全灭，白那队约 160 秒打完 5900。
- **琥珀虫落点**：提法列特两个部门落在 `departPassageList[1]` = `group@48` / `group@52`（DEPARTMENT），不落主房间 `group@47` / `group@51`；落地伤害半径 8.5 ÷ 4/3 = 6.4 个地图单位；每条虫一生只生 6 只黄昏（`CheckSpawnCondition`，列表只增不减）。
- **琥珀蹲守实测**（第 42 天第 3 次）：196 秒打掉 1463 / 14000 HP，死 11 人，没有一个死在蹲守的走廊里：都是去打沉默乐团、打醒恐慌员工、或在它旁边被终章杀的。虫生满 6 只黄昏之前每次露头只有诱饵在打；生满后一条虫停在 `group@48`，12 人 22 秒打掉 1000 出头。
- **CircusDawn**（80 HP，小丑正午死后几秒生）：在收容室门口施法 20 秒，让那只异想体计数器 −1，再瞬移去下一只。带着它们进午夜会把沉默乐团弄出逃（清空能源、终章杀恐慌的人）。704 日 L8 最后几份工作等考验单位清完 12 秒再开（`last_fill` 的 `since_ordeal`）。
- **午夜后的 L10 熔毁**：L8 满槽时多派的工作在午夜出来后才开工，会填满 L9 的槽（50 秒内 2 -> 13），打到一半来一轮 10 只熔毁。704 日 L8 只派刚好满槽的份数（`last_fill`）。

### 琥珀黄昏实测（第 8 周目第 38 天第 2 次、第 42 天第 3 次的 trace，`play/bugdusk.py`）

- **走得很慢**：20.5 格的走廊走 33–38 秒，45 格的 `group@74` 走 70 秒，约每秒 0.65 格（员工 3.8）。从一头出现、朝另一头走、不掉头，到头后随机瞬移到另一条横向走廊。`docs/wiki` 的"移速 18"不是这个单位。
- 只打正面 4 ÷ 4/3 = 3 格，约 2.5 秒一下，HE 护甲 R 0.64 实测 27–32、R 1.2 约 60。站在背后不挨打；两条虫会夹击。
- 第 42 天 40 人的面板 DPS（对它）合计约 214，前 15 人约 130，550 HP 的一条一组人 8–15 秒。
- **实战**（第 43 天第 2 次）：10 条用 537 秒清完，死 1 人（新瞬移来的虫正好出在他身边）；前 8 条 190 秒，最后一条游荡 250 秒没人够得着背后 -> 只剩两条时正面也上（`FEW`）。
- 704 日遇到它不再重开：`bugdusk.Hunt` 停派日常，近战只从背后上，远程（射程 ≥8）两边都行，别的人在主房间回血。粗模拟（真实地图、真实装备）16 次里 14 次清完，230–470 秒，死 0–5 人；死 8 人或 900 秒没清完才重开。没有重开额度时照旧躲着做到能源达标收工。

## 比纳核心 905（源码核实，2026-12-15；`BinahCoreScript`、`BinahBoss/*`）

第 9 周目第 43 天第一次就打过（plan.md 12.28）。打法见 plan.md 12.19，代码 `play/binah.py`。

- 本体 metaId 400002，`sefira-binah-5` 出生，移动 2.5。三个阶段各 4000 HP（第 49 天 2400）。换阶段回满，到下一次放熔毁前无敌。
- 通关 = 打掉 P3。和能源、熔毁等级无关，没有时间限制。只有员工和兔子能伤她。
- 防御（四种伤害一样）：平时 0.8；黑雾熔毁在场 0.1；黑雾解掉后 30 秒 2.0；石柱熔毁在场 0。
- 特殊熔毁每次抽设施里 15% 的异想体（工具也算），石柱 20%；比纳部门、出逃的、正在工作的不抽。开工就算解。一组里爆一只，整组失败。它们不推熔毁槽，所以只解熔毁就不会来考验。

| 熔毁 | 时限 | 全解 | 爆了 |
|---|---|---|---|
| 金色 | 60 秒 | 她趴下 30 秒（BinahIdle） | 每秒回 1 HP |
| 黑雾 | 45 秒 | 防御 2.0，30 秒 | 防御留在 0.1 |
| 波动（P2 起） | 60 秒 | — | 黑 17–20 的黑波 |
| 石柱（P3） | 45 秒 | 防御恢复 0.8 | 八个方向各飞一根，70–84，收容室里也会中 |

| 招式 | 范围 | 伤害 |
|---|---|---|
| 黑刺（每次放熔毁前） | 全设施随机 20 人 | 黑 33–40 |
| 刀波 | 她所在走廊、面朝的一侧全部 | 随机类型 220–300 |
| 石柱投掷 | 面朝方向一条直线 | 随机类型 70–84 |

- 出手条件：有人在 4 以内。熔毁都解完且 60 秒冷却过了 -> 黑刺 + 放熔毁；否则刀波、投掷各一半。没人靠近就在部门之间走。
- `BinahMovement` 20–25 秒里不出手。P1 放完熔毁不接它，P2、P3 接。
- P3：每次出手后 70 秒强制打断（熔毁清空、再来一次黑刺 + 石柱）。P3 禁止暂停，可以调速。
- 只能在第 42–45 天开，要 905 在进行中、中层三个核心完成。开核心时不看部门开放度（开放度只管领任务）。
- 只读状态：`reflect.get path=SefiraBossManager.Instance.CurrentBossBase.model.script depth=1` 的 `_currentPhase`、`_currentAction`、`_isInvincible`；`.overloads[GOLDEN].overloadedCreatures`；`._phaseExecution.overloadTimer.started`。第 49 天前缀换成 `CurrentBossBase._binah.model.script`。

## 第 46–50 天（源码核实，2026-12-15；`KetherBossBase` 及子类）

`coreSuppression` = `KETHER`。第 46 天已实战（下面「第 46 天实测」）。代码 `play/kether.py`。

| 天 | 过关 | 规则 |
|---|---|---|
| 46 | 能源满 + 打掉「爪」 | 黎明、正午、黄昏各来 1、2、4 个 WAW 级调律者；L8 槽满出「爪」 |
| 47 | 能源满 + **L6 槽满** | 开工时、L2、L4 槽满时打乱按钮；L3 槽满起四项 −50；L4 起工作不能取消，平时不回血，每次熔毁时回满 |
| 48 | 打倒红雾（每阶段 1800），或能源满 + **L10 槽满** | **全天不能暂停、不能调速**；L4 槽满出红雾；×5 伤害 L4 前 2 种、L4–6 没有、L7 起 3 种 |
| 49 | 打倒比纳（每阶段 2400），或能源满 + L10 槽满 | 侯克玛规则（暂停死人）；L4 槽满出比纳，L8 槽满她停下 |
| 50 | 能源满 | 没有考验、没有熔毁；过关直接进片尾 |

- 爪：3000 HP，四抗 0.4。每挨 120 伤害就停 8–10 秒回 150；这段时间挨 200 以上会倒地 10–12 秒。橙色冲刺红 100；蓝色黑 25–35 打 8 人；HP ≤25% 出苍 60–85 打 6 人。蓝色和大招只挑没在工作的人。
- 第 47、48、49 天早上分别检查上、中、下层核心。第 47–49 天人死光 = 坏结局。
- `Phase()` 认得这五天的全部场景。剧情跳过照旧。第 50 天没有结算界面：场景 `EndingCredit`，phase = `credits`，发 `credits.skip` 回标题。
- 第 46 天起没有空收容室，抽到的留在等待队列，满 2 只后不再出抽取。

**插件改动（2026-12-15，已部署；第 46 天用过 1，其余没有实战过）**
1. `hostiles` 和 `agent.suppress` 认得科特尔日子核心里的 Boss（`bossBaseList[i].modelList`），只列 `IsAttackTargetable()` 为真的。提法列特、侯克玛的本体不列；第 49 天比纳停下后（L8 槽满）也不列。kind 是 `boss`；id 会和别的单位重复，镇压时带上 `kind=boss`。
2. `meltdowns[]`、`pauseLocked`、红雾和比纳的状态字段：见「新字段」。第 48 天 ×5 的伤害类型仍用 `reflect.get`。
3. 没做：第 47–49 天没有重开额度时安全退出的命令（现在用 `game.title`）。

### 第 46、47 天实测（第 9 周目，2026-12-16，`logs/play/run9-day46|47.trace.jsonl`）

和下面第 8 周目的记录冲突时以这里为准。

**第 46 天**
- 一次只打一个最安全：调律者的技能计时只在附近有人时走。两个正午约 130 秒清完，0–1 死。
- **红倒下时武器上的激光还会扫 1–4 秒**（`FixerRedAnim.OnCalled` case 4–6），红 70–100，沿水平线穿墙。它死后 5 秒谁也别动（`Fixers.falling`）。两次尝试各死 1 人。
- 兔子在场时整个部门封死：走到边上被传回来，一直挨打到没有目标。代码已不用（`Rabbits.USE = False`）；换进程会从游戏里重新认出在场的兔子。
- 爪的阶段能只读看到：`reflect.get path=OrdealManager.instance.ordealCreatureList[i].script._phase`。倒地（GROGGY）时全员一起打，约 14 秒从 2543 打到 1028。
- 武器的面板按一次挥击算会低估多段武器，`hod10.SWING_HITS` 记段数。
- 905 完成后，死人的装备回仓库，不再丢。

**第 47 天：过关判定**
- `KetherUpperBossBase.IsCleared`：能源 ≥ 需求，且 `QliphothOverloadLevel >= 6`。科特尔的 Boss 类把这个属性改写成 `_currentQliphothLevel`（`KetherBossBase.cs:19`），它在槽满时记下**刚满的是第几级**，比 `manage.state` 的 `meltdownLevel` 小 1。所以要 **L6 槽满**（第 3 次结束时最高熔毁 L7）。之前写的“L5 槽满就够”是错的。
- `SefiraBossManager` 每帧判，考验在场也当场过关。第 3 次黑、白都还活着（988、991 HP）就结束了。

**第 47 天：四个干扰**

| 干扰 | 实测 |
|---|---|
| 马库特 | 开工时按钮就已经打乱，之后只在 L2、L4 槽满时再打乱。派工一被接受就能从 `skill` 读出实际工作，几秒内探完 |
| 耶索德 | L2 槽满起画面模糊，只影响画面，对接口没有影响 |
| 霍德 | L3 槽满四项 −50（最低 10）：HP、精神上限各少 50，走路、攻击变慢。员工等级不变，L5 还是 L5 |
| 聂扎克 | L4 槽满起工作不能取消，主房间、子弹都不回血；从 L4 槽满起，每次槽满全员回满。恢复子弹没用，抗性盾照样能用 |

- **−50 之后不要打调律者**：黑的范围技（4 格内，合计黑约 50）一下打掉近半血和精神，30 秒左右的全走廊技再打一轮，人同时恐慌、互相打死。
- **躲着做工作几乎没有代价**：L3 满时先让每人站进自己要做的收容室，考验一来原地开工。L4 一档 51 秒、L5 一档 58 秒推满。第 3 次约 220 秒里 1 次恐慌、0 死。
- 每次工作的能源 ≈ 成功率 × 箱数。一无所有、碧蓝新星、CENSORED 一次实得 21–31，WAW 17–23，TETH 约 8–12。第 3 次 L1–L3 攒到 1156（含黎明奖励 178），第 2 次 989。
- 碧蓝新星一次约 56 秒，超过 60 秒做的人就死，−50 之后不能碰；代码在 L3 槽到 9 后停做。
- **CENSORED 的 P 按钮是献祭轮盘**（`Censored.HasUniqueCommandAction(4)`），按按钮编号判，不看映射后的工作。按到会弹出轮盘，游戏停住（`pauseCaller=ROULETTE`）；`ui.click path=RouletteWindow/Canvas/Integrate/Panel/Exit` 取消。代码已禁止（`malkut.SPECIAL_BUTTONS`）。
- 探按钮不能拿有进门即死条件的异想体：第 1 次进了计数器归零的热心的樵夫、穿荣耀之羽进了冰雪女皇，各死 1 人（`PROBE_NO`）。
- 躲的那 220 秒里没有异想体出逃（红舞鞋、热心的樵夫计数器到过 0）。第 1 次黑放出过焦化少女。

### 第 48 天实测（第 9 周目，2026-12-16，`logs/play/run9-day48.trace.jsonl`）

第 1 次就过关：1487 游戏秒（约 25 分钟，正常全程 1 倍速），死 3 人，没重开。打法是不打红雾、只推槽（plan.md §12.22）。

| 槽满 | 时刻 | 能源 | ×5 | 出现 |
|---|---|---|---|---|
| L1 | 246 | 261 | 红白 | |
| L2 | 478 | 608 | 红苍 | 白 |
| L3 | 624 | 711 | 白黑 | 红、黑 |
| L4 | 676 | 1007 | 无 | 红雾 |
| L5 | 约 1030 | 1778 | 无 | |
| L6 | 1285 | 1880（1078 秒已满） | 无 | |
| L7 | 1383 | 1880 | 红黑苍 | 黄昏四个 |
| L8 | 1384 | 1880 | 三种 | 爪 |
| L9 | 1437 | 1880 | 白黑苍 | |
| L10 | 1484 | 1880 | | 过关 |

- **过关要 L10 槽满**，升到 L10 时没有结束，又等了 47 秒一整槽。共 150 个工，不是 135 个。
- **白调律者祈祷时把伤害弹回给打它的人，类型跟着武器**（`FixerWhite.CanTakeDamage`）。红苍点亮时 ×5，十几人一下各掉 70–120，死 1 人。所以有灯亮就不打白（已写进 `kether.evade48`）。
- 另外两人死在齐射后的 35 秒里：红的激光、苍的单体，L4 帕克和 L5 米凯拉。
- 红雾全程没有打到人，也没有人穿过 `group@56`。
- 这一天不能暂停，但停掉客户端、改代码、再跑 `play day` 能接手。中间约 17 秒没人指挥，没有人死。

### 第 48 天自动收工与判死（第 10 周目）

- `t=1507.4` 是最后一次成功的 `manage.state`。下一批里该命令失败，但 `events.drain` 仍有 `t=1508.62` 的 8 条结算死亡，进 result 后的 `agent.damage deaths=true` 也有全部 13 条。自动收工要按员工 ID 对账，不能只看上一帧的 dead。
- `EventLog.cs:172` 的 panic 事件也包括失控。看快照的 panic 和 state 区分。游戏先执行失控行为自己的结算回调，再杀死仍恐慌的人（`AgentModel.cs:810–822`）。例如樱下墓的控制在 t=1499.73 已解除，不能把这次失控直接记为死亡。
- 盾标称 50 点、15 秒，单击伤害达到剩余盾量时整击穿透（`BarrierBuf.cs:66–85`）。白调律者的云可以反复命中收容室中的人。多人同时工作也可能一起掉精神，优先看 `events.drain` 的 dmg 来源和类型。
- 这局 t=0.6 快照为 speed 1，t=1.3 的 `time.speed level=3` 返回 3，t=1.5 快照也为 3。不能假定速度按钮必然无效。客户端在第 48、49 天都禁止暂停、步进、调速。

### 第 49 天实测（第 9 周目，2026-12-16，`logs/play/run9-day49.trace.jsonl`）

| | 模拟（普通） | 实际 |
|---|---|---|
| L1 / L2 / L3 槽满 | 约 235 / 500 / 800 秒，能源 230 / 580 / 1040 | 213 / 428 / 658 秒，能源 251 / 629 / 1224 |
| 齐射时 | 能源 1300–1600，33 人 | t=1101，能源 1779（正午在 L3 就来了），30 人 |
| L4 满到 L8 满 | 约 70–85 秒 | 75 秒 |
| L4 满到过关 | 115–134 秒 | 137 秒 |
| 死亡 | 0 | 齐射前 0；过关时失控的 2 人死亡 |

- L4、L5 在同一秒满（30 人一起进门）。L6 用了 30 秒，L7 17 秒，L8 28 秒，L9 23 秒，L10 39 秒（都是游戏秒）。
- 比纳出来先放黑刺，收容室里的人也中：梅森（L4，HP 低的新人）剩 2 HP 并恐慌，到过关都没醒。她没有直接打死人。特殊熔毁落在 5 间没站人的和刚做完的异想体、工具上。
- 齐射后熔毁爆掉约 15 只：稻草人、亡蝶葬仪、空虚之梦出逃，能源从 2000 掉到 1755，L9 满之前补回来。能源满了以后仍然会被熔毁扣掉，过关看的是 L10 满那一刻和之后的能源。
- 弗洛伦撒被食梦貘控制（`Uncontrollable_Baku`），点了两次没醒，过关时死亡（`OnStageEnd`）。过关时恐慌、失控的人都会死。
- 1 倍速：1 游戏秒 = 1 墙钟秒，L4 满之前约 18 分钟。整天没有发过 `time.pause`、`time.step`、`time.speed`，没有触发暂停惩罚。
- 实战发现的错：`Workday.stop` 先把 Boss 从状态里去掉，`decide` 就看不到比纳在哪条走廊，避让没有生效（人都在收容室里，没出事）。已修（`kether.only_boss` 把 Boss 留在 `s["bosses"]`）。

### 第 46 天实测（第 8 周目，2026-12-15，`logs/play/run8-day46.trace.jsonl`）

**什么时候来**：黎明约 L2 槽满（t≈125），正午在 L3–L5 之间，黄昏 L6 槽满，爪 L8 槽满。一档没清完，下一档照样叠上来。

**调律者**（WAW，红白黑 1000 HP，苍 1300；免疫自己的颜色，白打黑苍、黑打红、红打黑、苍打白最疼）

| | 伤害和规律 | 怎么死人 |
|---|---|---|
| 红 | 3 格内有人每 20 秒一套近身技能，5 格内所有人红 25–30×3；激光红 70–100，沿水平线穿墙，收容室里也打得到 | 第 3 次一发激光打死 11 人 |
| 白 | 同一条走廊有人（含文职）40–45 秒后放第一圈激光，之后每 55–60 秒一圈（这时无敌）。白云铺满全设施，每人掉 40–60 精神，约 6 秒 | 精神 55 的新人挨一两圈就恐慌，互相打死（第 1 次恐慌 32 次） |
| 黑 | 在有收容室的走廊待约 30 秒，整条走廊的计数器清零 | 放出幸灾乐祸、炎雀、雪橇 |
| 苍 | 单体，每下按最大 HP 的约 10–30% 掉 | 慢慢磨死残血的 L4 |

- **红激光的计时只在 15 格内有人时走**（`FixerRed.cs`）：第一发 25–30 秒，之后隔 45–60 秒。所以能按交战时间预测。
- 白 HP 跨过 70 / 40 / 10% 时祈祷，这时打它会弹回来。
- 打死一个正午以上的调律者或一档考验清完给大约 250–330 能源（第 3 次 1046→1298、1138→1474）。
- 它们满设施走动，经过电梯时 `passage` 是空的，别当成打不到。

**黑放出来的异想体**（第 4 次，trace t=354、421、518，`FixerBlack` 把整条走廊的计数器清零）
- 炎雀：同走廊每人每秒红 5；被打过之后冲撞白 90–110，恐慌就死。45–90 秒后自己回去，黑还活着就又被放出来。代码现在把它的走廊当禁区（`kether.fire`）。
- 梦中的洋流（200 HP）：横冲红伤，满血也一发死，约 10 秒死 10 人。**代码还没有躲它的规则**，它会被当普通出逃者派人去打。

**爪**（3000 HP，四抗 0.4）
- 大招在 HP 从上往下跨过 25% 时马上放，**冷却中也放**；它回血超过 25% 再被打下来就又放一次。引导 6–9 秒，引导和瞬移时无敌。
- 大招点名 6 个不在收容室、不在工作的人，苍 60–85（按最大 HP 的百分比）。我们的苍抗多是 1.5，满血也一发死：第 3 次两轮死 7 人。对策是跨线后全员进收容室，它放完会回 150 HP。
- 普通阶段 14–16 人（HE、WAW 武器，没有 ALEPH）净输出约每秒 19，3000 打到 700 用了 160 秒，没死人。
- 兔子对白：76–89 秒能打掉 1000 HP，扣当前能源 25%。一天一次，用在黄昏的白上就没有给爪的了。

**输出**：20 人左右到齐后实际每秒约 25–35，是估计值（`swing` 合计）的一半。三五个人零散去打，200 秒打不死一个。

**回血**：部门主房间每 10 秒回满额，本部门其他走廊和收容室半额；**部门里有出逃单位就停**（`Sefira.OnFixedUpdate`）。

**其他**
- `day.restart` 回到当天开工时的部署：已雇的人、已花的 LOB、买的装备都保留，只撤销工作日里的损失。
- E.G.O 库存上限比 codex 的 `maxNum` 多 1，最多 5：格布拉核心（705）的奖励（`EquipmentTypeInfo.MaxNum:101-109`，薄暝、失乐园等四件除外）。代码用 `knowledge.ego_max`。
- 工作日中途停掉 `play day` 再运行会接着打，不算重开。新进程的死亡数从 0 算起，兔子是否用过也会忘。
- 韦尔奇乐牌汽水（`Wellcheers.OnReleaseWork`）：结果“差”或做完时恐慌，员工 10 秒后死亡（第 9 周目第 9 天差一点）。裸巢（`ViscusSnake.GetSkillProb`）：做完时按 差 60% / 普通 30% × 已损失生命比例 感染，等于死亡。两条都在 `knowledge.RULES`（`bad_kills`、`infect`），算进 `workvalue.evaluate` 的死亡概率，超过 3% 不派。裸巢要自律约 100、红抗 ≤0.6 的 L5 满血去做（约 1.4%）。

## 练级、假恐慌、延迟致死（第 9 周目第 11 天，源码 + 第 9–10 天 trace）

- **核心已完成的部门不熔毁**：`CreatureOverloadManager.ActivateOverload` 跳过 `clearedBossMissions` 部门的异想体。开着的部门都完成核心后，熔毁等级只用来引出考验：黎明 L2、正午 L3–5、黄昏 L6–7（第 21 天起）、午夜 L8（第 26 天起）。到 10 级后照样能工作。所以第 21 天前 L5 以后不会再来任何东西，加班只受真实时间限制（`schedule.TRAIN_DAYS`）。
- WAW、ALEPH 的过载成功率减益在每次槽满时清零（`ResetProbReductionCounterAll`），10 级后也一样，所以“每级做一次”要按槽满次数数，不能按熔毁等级数。
- **假恐慌**：`AgentModel.IsCrazy()` 把 CANNOT_CONTROLL 也算进去。韦尔奇乐牌汽水结果“普通”时员工喝饮料 5.7 秒就是这个状态，插件会记成恐慌、列进 `hostiles`（`panic` 为假）。第 10 天的 6 次“恐慌”全是这个。`realtime.harmless_crazy` 过滤收容室里的这种人；以前会派白伤武器的同事去打他。
- **人皮启示录 T-09-90**（`ProphecyOfSkin.cs`）：当天用过它的人（开工、收工清空名单）恐慌时立刻死亡。日常不派工具；比纳核心解工具熔毁时只让一个人反复用；`client` 拒绝手动 `agent.kit` 到它（`accept_panic_death=true` 放行）。
- **蜂后 T-04-50**（`QueenBee.cs`，计数器 1）：冷却结束时差 70%、普通 50% 归零，给本部门随机 3–5 人挂孢子（20 秒共红 80，移动减半），死者生工蜂。**高鸟 O-02-62**（`LongBird.cs`，计数器 2）：差 70%、普通 50% 掉 1。两条以前都没有规则，掉计数器概率被算成 0。

## 异想体和考验的坑（第 9 周目第 21–30 天，源码 + trace）

- **穿刺乐园 O-04-72**（`BloodyTree.cs`，计数器 3）：有人在里面工作、收容室又不在画面里时，计数器立刻 −1、之后每 10 秒 −1，归零时里面的人直接死。工作结果只加不减。出逃后在画面里什么都不做，离开画面后每 3 秒对整条走廊黑 150 并瞬移。画面判定是矩形相交，碰到边就算。对策：`knowledge` 的 `camera_on` + `workday.camera_lock`，没进画面就不派工。第 28–30 天默认镜头就拍得到它；镜头锁的实测见最后一节。
- **空虚之梦**（100060）：出逃的羊不要打，打了会让人睡着、恐慌，路易斯就是这样没的（`no_suppress`）。员工失控到收工也算损失，日志的死亡数要和结算的存活人数对一遍。
- **巨树汁液 T-09-80**（300005）：每天第一次使用爆炸概率是 0（`explodeLevel`），之后才涨。观察等级 4 要用 10 次，所以每天用一次。
- **热心的樵夫 F-05-32**（计数器 1，收工回满）：每天能安全工作一次，约 15–18 PE。
- **高鸟 O-02-62**（游戏里叫审判鸟）：只在计数器是 2 时派工，约 4 天观察满。
- **紫色正午**（`OutterGodNoonOrdeal`）：只伤落点部门的员工，第 23 天一下打死 1 名 L5。可能出正午时让人离开主房间（`noon_room`）。
- **绿色黄昏**：会放出绿色正午的机器人，黄昏打完它们还在走廊里，血少的人路过就死（`frail`）。
- **普通日死人**：`play day` 停在暂停状态、退出码 3。再运行一次会接着打，要重来用 `day.restart`。

## 903、904 的判定，第 31–40 天的异想体（第 9 周目，源码 + trace）

- **903**：比纳开着就会判，仓库和身上的 ALEPH E.G.O 共 8 件。第 36 天（比纳第一天）收工时结算。**904**：`CREATURES_IN_CONDITION_ALL`，设施里每一只（含工具）观察等级 ≥4，比纳 4 级起能领；别碰我和等待队列里的不算。两个都在收工（`OnStageEnd`）时结算，核心日不判。
- 插件的 `day.end` 只看任务是否已完成，904 到 1/1 仍会拒绝；`workday.settled_at_end` 判断进度够了就带理由 force（第 40 天）。
- 工具的图鉴 100%（`IsMaxObserved`）要 5 级，904 只要 4 级。
- **穿刺乐园的镜头锁实测有效**：第 31 天开工前镜头收到画面半高 8，工作时计数器没掉过。第 36 天它和幸灾乐祸同时出逃，镜头锁着树，两只都站在自己收容室里直到收工。
- **幸灾乐祸**（`LookAtMe.cs` `UniqueEscape`）：不在画面里什么都不做。
- **蜂后的孢子**：回血子弹对中了孢子的人无效，只有红抗护盾（`RESIST_R`）能挡。
- **歌唱机 O-05-30**：熔毁归零后走进去的人会死；没人进去就没事，所以不派人。
- **回溯之钟 D-09-104**：不熔毁。用 5 次观察 4 级，9 次全满；只在 `lampSlots[2]` 没亮时用。
- **一无所有 O-06-20**：观察可以用存着的 PE 买满，不做日常工作。
- **绝望骑士**（`KnightOfDespair`）：没有计数器，只有受祝福的人死亡或恐慌才出逃，祝福只来自“优”。不工作就不会出逃。
- **比纳核心的熔毁**不选比纳部门的异想体，也不选 300110、300101、100024（`BinahCoreScript.cs:626`）。

