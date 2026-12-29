# 生成地图数据

`data/` 不随源码分发，全部从自己的游戏生成。适用版本 1.62.3.3；游戏更新后要重新导出。

## 1. 主数据：truckermudgeon/maps

地图 JSON 由外部工具 [truckermudgeon/maps](https://github.com/truckermudgeon/maps)（GPL-3.0，实际用的提交是 `43f52224`）
的 parser 导出，需要 Node.js 和能编译原生模块的工具链（MSVC）。

```bat
git clone https://github.com/truckermudgeon/maps
cd maps
git checkout 43f52224
npm install --ignore-scripts -w packages/clis/parser -w packages/clis/generator
cd packages\clis\parser
npx node-gyp configure && npx node-gyp build
set NODE_OPTIONS=--max-old-space-size=16384
npx tsx index.ts -i "C:\Program Files (x86)\Steam\steamapps\common\Euro Truck Simulator 2" -o "<本目录>\data\map"
```

- `--ignore-scripts` 用来跳过 postinstall 的符号链接步骤；没开“开发者模式”的 Windows 上那一步会失败。
- 导出约 3 分钟，读 1828 个 sector 文件。结果是 `data/map/europe-*.json`，几百 MB。
- 换数据后删除 `data/map/ets2bot-cache.pkl`，否则会继续用旧缓存。

## 2. 红绿灯编号：`ppd_semaphore_ids.json`

导出文件没有 `.ppd` 里每个信号灯记录自己的 `id`，而路口曲线的 `semaphoreId` 指的正是这个 `id`（见 `notes.md`）。
补法：

1. 在 maps 仓库的 `prefab-ppd-parser.ts` 里，让 `semaphores: rawPrefab.semaphores.map(...)` 多输出一个 `id` 字段。
2. 用同样的命令导出到另一个临时目录，然后还原改动。
3. `python scripts/semaphore_ids.py <临时目录>\europe-prefabDescriptions.json`

缺这个文件时所有红绿灯都对不上停止线，不能上路。

## 3. 可选文件

生成下面两个文件的脚本没有保留，这里只写格式。它们的内容都能从 `.ppd` 读到。

| 文件 | 格式 | 缺失时 |
|---|---|---|
| `data/map/ppd_spawns.json` | `{"prefab/….ppd": [[type, x, z, yaw], …]}`，prefab 局部坐标 | `spawn_points` 返回空：没有公司车位、加油泵、卸货点的位置和朝向 |
| `data/map/ppd_triggers.json` | `{"base.scs/prefab/….ppd": {"triggers": {"0": [{"i","action","range","resetDelay","resetDist","flags","x","y","z","nb"}]}, "spawnTypes": …}}` | `navigate.trigger_polygons` 用触发点的凸包代替；`mission/observe.py` 不产生 prefab 内的触发区事实 |

主导出的 `prefabDescriptions` 里有 `spawnPoints`（类型、x、y，没有朝向）和 `triggerPoints`（x、y、action），可以作为起点。

## 4. 自动生成的文件

第一次用到时由代码生成，不用手动处理：

- `data/map/ets2bot-cache.pkl` 等 pickle 缓存；
- `ets2bot-lane-shift.json`、`data/sim/look_lane_shift.json`：每种道路外观的车道横移；
- `ets2bot-game-defs.json`、`ets2bot-names-<语言>.json`：`lanegraph.py` 从游戏归档只读提取。
  游戏目录取 `ETS2_GAME_DIR`，默认标准 Steam 路径；`ETS2_HOME_DIR` 是“文档”下的游戏目录，用来判断界面语言。

## 坐标约定

- 地图的 (x, y) 就是世界坐标的 (x, z)；节点的 z 是高度。
- 节点朝向 r（弧度）对应方向 (cos r, sin r)。遥测的 heading 是圈数 h，前向为 (−sin 2πh, −cos 2πh)。
- 车道宽 4.5 m。道路中线是三次 Hermite 曲线，切线长等于弦长；这样重算的高度与遥测相差约 1 cm。
- prefab 局部到世界的旋转 = 原点节点朝向 − 描述文件里该节点的朝向。
- 寻路状态是（节点 uid，方向），不是单独的节点。
