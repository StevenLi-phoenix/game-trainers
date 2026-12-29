# 架构

ets2bot 有两套驾驶栈：

- **新栈**（默认入口 `python -m ets2bot.run`）：任务状态机 + 滚动时域搜索。搜索直接输出油门、刹车、方向，没有 PID，也没有路径跟踪器。
- **旧栈**（`autopilot`、`follow`、`lateral`、`traffic`、`yard`、`roadjoin`、`deliver`、`rest`、`trip`）：路径跟踪 + 速度剖面 + 阻塞式流程。
  真实游戏里的行驶记录都来自它。现在由模拟器的 `--driver old` 使用，在游戏里没有命令行入口，要从 Python 调 `ets2bot.run.cycle`；新栈也复用其中的地图和界面函数。

## 数据流

```
任务层   mission/machine.py + table.py   状态表：接单、规划、驾驶、休息、加油、卸货、拖车
         mission/observe.py              遥测 + OCR + 地图位置 → 可观察事实
         mission/skills/                 每个状态对应的动作（界面、驾驶）
           │ DriveTask（目标、模式）
路线层   routing.py    节点路线，按时间代价
         lanedp.py     车道级动态规划：在哪一段变道、是否错过出口
         tripplan.py   休息和加油停靠点
           │ LaneRoute
控制层   executor.py   每个 tick：读状态 → 组搜索问题 → search.solve → 发出输入
         search.py / search_area.py      道路模式 / 场地模式
         world.py  predict.py  rules.py  周围物体、占用预测、交通规则
         rig.py  actions.py  ident.py    车辆模型、动作集、辨识参数
         body.py                         转向灯、车灯、发动机、手刹
           │
接口层   shm.Bridge（自有插件）  ets2la_mem.ETS2LA（第三方插件）  screen / ui / winput（OCR、键鼠）
         模拟器用 sim.SimBridge、SimTraffic、SimClock 替换前两者和时钟
```

规则：

- 单进程、单线程。`mission/runner.py` 是唯一写 `enabled` / `axes_enabled`、唯一调用 `pump()` 的地方。
- 任务层以下只通过 `BridgeLike`、`TrafficLike`、`Clock` 三个协议接触外界，所以同一份代码能在模拟器里跑。
- 超出一个 tick 的计算（规划、首次求解、OCR）只在手刹拉起时经 `ctx.run_blocking` 执行。原因见 `notes.md` 的“心跳”。
- 任何退出路径都释放全部输入。

## 自有插件 `plugin/`

`ets2auto.dll` 用 SCS 官方 SDK 编译，没有内存补丁，也没有 hook：

- `Local\ETS2AutoTelemetry`：遥测，序号锁（seqlock）保护；
- `Local\ETS2AutoControl`：方向、油门、刹车和按钮，注册成一个语义输入设备，不需要在游戏里绑键；
- 控制端心跳超过 600 ms 没更新，插件就把所有输入归零。

Python 端 `shm.py` 是同一布局的 ctypes 镜像。改头文件后两边一起改，用 `plugin/tools/layout.cpp` 打印偏移核对。

## 车辆模型与搜索

- 状态：后轴中心 (x, z)、牵引车航向、铰接角、前轮角、速度、挡位方向、油门与刹车的滞后状态。
- 运动学牵引车—半挂车模型；横摆增益用辨识出的有效轴距 L_eff(v)，不用几何轴距。
- 动作的档位由模型误差决定：两个输入的效果在误差带内分不开，就不算两档。
- 时域长度 = “正常刹停”“完整变道”“横向恢复”所需时间中最长的一个，因此每个计划末尾都能停住。
- 约束按优先级处理，不用权重相加。

| 编号 | 约束 |
|---|---|
| C1 | 车辆轮廓在允许区域内 |
| C2 | 不与预测占用重叠，保持跟车时距 |
| C3 | 变道时目标车道后车的间距足够 |
| C4 | 不超过限速，留出速度误差余量 |
| C5 | 横向加速度、方向输入、铰接角在模型有效范围内 |
| C6 | 红灯、黄灯时不越过停止线 |
| C7 | 先打灯，3–5 秒后车身才压线 |
| C8 | 没有变道意图时不横移；路口内一般不变道 |
| C9 | 计划末尾接一个正常刹停，且仍满足以上约束 |
| C10 | 不从近侧超车 |

数值只取四类来源：遥测实测、地图、法规（UN R79、96/53/EC、德国 StVO、英国 Highway Code）、日志辨识。
隧道和湿滑路面没有可用的检测手段，按最严处理：跟车 4 秒。

**场地模式**（停车场、公司院子、加油站）用同一模型做混合 A*。只有前进：倒车模型还没有辨识，`allow_reverse` 固定为关。

## 车道与路线

- 路由状态是（节点，方向）。车道按离中央隔离带的顺序编号，按进出方向排序，不靠几何阈值猜。
- “转弯”由拓扑定义：入口车道能到多个出口时，航向变化最小的是直行，其余是转弯。
- “环岛”是 prefab 曲线图里有环的路口。
- 车道动态规划按字典序比较：先总时间，再是否靠近侧，再变道次数。错过出口的代价是真实绕行时间。
- 左行/右行按国家判定，当前地图里只有英国是左行。

## 代码注释里的编号

注释引用的是一份没有收录的内部设计文档。编号含义：

| 编号 | 主题 | 主要模块 |
|---|---|---|
| §1.2，`A-*` | 验收指标：出铺装面、碰撞、罚款、限速、误刹、变道、打灯、间距、实时性 | `tests/replay/ametrics.py` |
| §2.1–2.2 | 分层、主循环、输入所有权 | `mission/runner.py` |
| §2.3.1–2.3.3 | 车辆模型、轮廓、动作与决策步长 | `rig.py`、`actions.py` |
| §2.3.4 | 允许区域栅格 | `lanegraph.py` |
| §2.3.5–2.3.7 | 约束、时域与计算预算、变道与打灯 | `search.py`、`rules.py` |
| §2.3.8 | 场地模式 | `search_area.py` |
| §2.4 | 节点路线、车道语义、限速、车道规划、左右行 | `routing.py`、`lanegraph.py`、`speedlimits.py`、`lanedp.py` |
| §2.5 | 其他车辆 | `world.py`、`predict.py` |
| §2.6 | 事实、目标、状态机、经验库、事件日志 | `mission/`、`knowledge.py`、`eventlog.py` |
| §2.7 | 休息与加油 | `tripplan.py` |
| §3.x | 接口定义 | `contracts.py` |
| §4.x | 参数来源表 | 见各常量的注释 |
| §5，E1–E11 | 辨识项目，见 `notes.md` | `ident.py`、`scripts/ident/` |
| §6 | 模拟场景与检查 | `sim/scenarios.py` |
| §7，P0–P13 | 内部模块包编号，对应 `tests/p*` | — |
| rdNN、OFNN、D1、L1… | 单次设计决定、未决事实的序号 | — |

注释里提到的 `tests/p2`、`p3`、`p4`、`p4a`、`p9b`、`p10`、`p12`、`tests/sim`、`tests/offline` 没有收录，见 README。
