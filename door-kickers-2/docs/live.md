# 实时指挥的协议

## 说意图（`squad.py`）

```text
One line per trooper: "1: step, step, ..."  ("1,3: ...", "all: ...", "+1: ..." appends to the current path)
Everything is a point on the map: x z in metres, read off the grid of chart(). There are no door or room names.
A point on a door, window or person (within 0.8 m) means that door, window or person. Leave the point out and it is the door or window at hand.
AIMPOINT = x z | enemy id | N NE E SE S SW W NW
MOVE
  path x z x z ...     draw the route yourself, point by point, exactly as written. This is the main way to move
  to x z [left|right]     the tool draws the route: along the walls, out of the lanes in front of doors and windows
      on a door or window: stand beside it, on your own side; left/right as he faces it
  enter [x z] [left|right]     through the door or window, off the doorway at once, along the wall into that corner. None = cross to the side away from where he stood
      a point that is no door: go through the one at hand to that point
  path|to|enter ... facing AIMPOINT     keep the gun on it for that leg. Legs can differ: path 1 2 facing 4 -3, path 3 2 5 2 facing NE
  climb [x z]     through a window; tables, sinks and low fences are vaulted on the way by themselves; vault x z forces a straight line over one
  extract     go to the extraction zone
  hold | release     stand still, path and later actions are kept | go on
  stop     cancel the current action and every order; drop kick     cancels only that action
DOORS, WINDOWS, WALLS
  breach [x z]     kicks an unlocked door, picks the right tool for a locked one
  kick open close lockpick lockgun crowbar hammer shotgun cutter torch steel spycam [x z]     a specific way
  smash [x z]     clear glass, curtains and obstacles
  plant x z     set a charge on the door, window or wall there; he waits. detonate = blow it, when you say so
THROW, SHOOT
  flash frag stinger smoke molotov [x z | enemy id] [left|right] [from x z]     on a door or window: in through it
      a closed door: he stands beside it, opens it and side-throws; left/right picks the side, from x z picks the spot
      nobody ever throws from inside a doorway or square in front of it: if no covered spot works, the step fails and says what does
  grenade AIMPOINT, rocket AIMPOINT     grenade launcher, rocket launcher
  suppress AIMPOINT     sustained fire (machine gunner)
  mountgun [id]     use a fixed machine gun, walking away leaves it
  reload, primary, secondary
  fire     silent troopers on target fire now
LOOK
  look AIMPOINT     turn the gun there once
  face AIMPOINT     keep aiming at that exact point while moving. Put it where the enemy will show up, at his distance, not just in his direction:
      on a point too close the gun swings off as he walks, and he has to turn before he can fire
  strafe AIMPOINT     keep that direction; unlock
STATE
  run walk crouch stand silent loud sync unsync cautious bold
      run = sprint, he does not fire until he walks again: never run past enemies, they stay behind him and shoot him in the back
      silent = hold fire until fire or a code; sync = walk at the pace of the synced men near him
      cautious (on at every start) = stop and shoot when an enemy is in sight, then walk on; bold = keep walking while shooting
  disguise     undercover troopers hide their guns
PEOPLE, OBJECTIVES  (no id = the nearest)
  secure [id]     untie a hostage, he then follows; follow, unfollow, sendout [id]; arrest [id]; persuade [id]     a civilian points out enemies; scatter [id]
  defuse, sabotage, use [id]
CODES: how several men move as one
  wait A|B|C|D|clear     wait here for the code, or until no enemy is in sight
  kick 3.1 -7 on A     works after any step: get there, get ready, act when the code is given
  watch() tells you when everybody waiting for a code is in position; then you call code("A")
  a stack on a door at 3.1 -7:   1: to 3.1 -7 left, kick on A, enter right    2: to 3.1 -7 right, flash on A, enter left on B
Lines with only states, looks, reload, weapon switch, detonate, hold or drop act at once, in the order written, and keep the path; together with moves they run in order.
Any such action ends the aim he is holding, as in the game: write "5: reload, face 3 -7". Only "all: silent|loud|cautious|bold" leaves every aim alone.
Other lines: "hostage 231: stay | leave"    "sniper: fire | aim 212 | watch x z"
```

- 写完立刻换成新命令，行首加 `+` 接在现有路线后面。
- 地方都用地图坐标说，单位米，北在上，x 向东，z 向南；点在门、窗、人身上（0.8 米以内）就是指它。`squad.py map` 列出门窗的坐标，标明哪些能看穿、能射穿；`squad.py chart 文件.png` 存一张带坐标刻度的整图，连同排好的路线。
- `to`、`enter` 的路线贴墙走，绕开门窗正对的方向；`path` 照写的点走。
- 只做玩家在游戏里做得到的事。几个人同时动用游戏自带的代号，由控制者自己喊；没有自动齐射、自动引爆、到齐自动放行。
- 做不到的步骤不会下，回执说明原因和能用的工具。投掷会回报落点，隔着矮墙会自动抛过去。
- `spot 3 -7` 列出那里有什么掩体、看得见哪些门窗，`cover 3 -7 from 5 -2` 列出能挡住那个方向的掩体。

### 瞄准

和手动玩一样：

- `look` 转过去一次，`face` 盯住一个点，边走边转枪口，`strafe` 锁定方向。站着不动时 `face` 不会自己结束。
- 盯着的时候再下换弹、蹲下、投掷、跑动，瞄准就结束，要重新下。`5: reload, face 3 -7` 是先换弹再瞄。
- `all: silent`、`loud`、`cautious`、`bold` 对应游戏的全队快捷键，不打断任何人的瞄准。
- 路线上的动作按写的顺序做。
- 从站的位置看不见指定的点时，回执会说明。

## 战报

`squad.py log [DEBUG|INFO|WARN|ERROR]`，程序里是 `Squad.story(level)`。

| 级别 | 内容 |
|---|---|
| `ERROR` | 队员、人质、平民倒下；任务失败和原因 |
| `WARN` | 受伤（位置、剩余血量、谁打的，看不见的只给方向）、护甲碎、被闪到、投偏或炸得太近、门被别人打开、动作被打断、人卡住 |
| `INFO` | 敌人倒下或被闪到、投掷物炸开的位置、做完的动作和用时、胜利 |
| `DEBUG` | 发现的人、动作开始、没造成伤害的命中、自己人开的门 |

## 底层连接

`127.0.0.1:47290`，每行一条 UTF-8 文字命令：`标记 命令 参数…`，回一行 JSON，`re` 是同一个标记，失败时 `ok` 为 false，`error` 是原因。最多 32 条连接。

| 命令 | 作用 |
|---|---|
| `hello 名字` | 起名，别人抢你的队员时会看到 |
| `claim 编号`、`release 编号` | 独占、放手。断开自动放手 |
| `new 编号 步骤; 步骤` | 换成新命令；步骤为空就是停 |
| `add 编号 步骤; 步骤` | 接在后面 |
| `now 编号 步骤; 步骤` | 马上按写的顺序做，路线不变 |
| `roe silent\|wait 0\|1` | 全队静默、遇敌停下，不打断瞄准 |
| `fire 编号…`、`code A`、`detonate` | 开火、口令、起爆 |
| `hostage`、`sniper` | 人质留下或离开、场外狙击手 |
| `state`、`sub n`、`story` | 要一份状态；每 n 帧推送一份，0 是停；战报事件 |
| `map`、`kit 编号`、`route x z x z`、`sight`、`cover`、`toss` | 地图和通行网格、装备、寻路、视线、掩体、能不能扔到（`toss` 带 `@门编号` 时按开门扔算，返回出手点） |
| `view 编号 [x z dx dz]` | 他此刻看得见的范围（多边形）；带坐标和朝向时是站在那里会看见什么，和鼠标停在路线上的视野预览同一个函数 |
| `missions`、`packs`、`mission n`、`barracks`、`assign`、`shelf`、`equip`、`deploy` | 关卡列表、任务包和解锁条件、进关（锁着的拒绝）、名单、选人、可换装备、换装备、部署 |
| `unlock`、`upgrade`、`doctrine` | 部署时花星星解锁装备、花战功升队员、点小队学说，条件和游戏界面里的按钮一样 |
| `records` | 让游戏重读存档副本里的成绩文件 `mapsaves.xml`（`squad.py skip-tutorials` 用） |
| `pause`、`resume`、`restart`、`exit`、`camera on\|off\|编号` | 暂停、继续、重开、退出、镜头 |
| `reload 路径` | 换上新编译的插件，这一局不断 |

`new`、`add`、`now` 的步骤：`go x z [x z…]` 寻路走过去，`line x z…` 照直线画，`face x z`、`look x z`、`strafe x z`，`act 动作号 目标 [格子]`，`throw 格子 x z`，`mode sprint|crouch|silent|wait|sync 0|1`，`gun 1|5`，`wait A|B|C|D|clear`。动作号是游戏的 `eActionType`（`python symbols.py enum eActionType`）。

自动镜头框住全队、他们枪口前方 6 米、交火的人和 30 米内看得见的敌人，底部给时间条留位置。全队分散时自动拉远，松了 3 秒以上才拉近。

## 状态

| 字段 | 内容 |
|---|---|
| `screen` | 3 主菜单，5 载入，8 关卡里 |
| `t` `paused` `result` `end` | 毫秒；是否暂停；1 进行中、2 结束；结束原因 |
| `me` | 自己人：`x z` 位置，`ax az` 枪口朝向，`hp`，`left` 剩余路线点，`ex ez` 路线终点，`doing`（`eHumanCommand`，42 空闲），`slot` `ammo`，`supp` 1 压制 2 压得抬不起头 |
| `seen` | 看得见的其他人：`kind` 1 敌人、2 人质、3 平民、4 已救，`down` 倒下，`gaveup` 投降 |
| `doors` | `[编号, 开, 锁, 坏]` |
| `acts` | `[编号, 队员, 动作号, 目标, 路线点, 状态]` |
