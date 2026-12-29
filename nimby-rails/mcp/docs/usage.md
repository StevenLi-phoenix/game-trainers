# 用法与限制

以下限制在 1.19.10.5bfaea3 上确认。

## 建一条线

1. 载入世界，`set_simulation_speed(0)` 暂停，读现场。
2. 准备站台端点和线路控制点。坐标是球面 Web Mercator 米，不是实际米：实际长度乘 `1/cos(纬度)` 才是世界长度。
3. `create_platform` 建站台蓝图，保存返回的节点 ID。同坐标不等于相连，后面都要用 ID。
4. 从站台端点 `extend_track`，最后用 `connect_track_endpoints` 接到下一站。
5. 用 `create_track_branch` 做渡线。终点要有到达、折返、出发的完整进路。
6. `get_track_build_checks` 查冲突，再用 `build_selected_blueprints` 建造。`build_all_blueprints` 会建造**全世界**的待建蓝图，参数里的节点只用于读回核对。
7. `create_line`、`set_line_name`、逐站 `add_line_stop`。环线每个方向一条线路，首站不重复。
8. `purchase_six_car_trains`，再用 `set_line_service(service=2)` 开客运。
9. 限时运行，看列车是否真的走通。蓝图建成和字段读回都不能证明通车。

每次修改前先记下“待执行”，成功后存原生 ID。中断后先查实际状态，再决定补哪一步。

## 参数

| 项目 | 限制 |
|---|---|
| 站台端点距离 | 50–500 世界米 |
| 双线间距 | 3–30 实际米，默认 5；副轨在行进方向右侧，负值会被游戏压到零 |
| 单段 / 延伸 | 1–10000 世界米 |
| 层级 `depth` | 建站、延伸、道岔 `-1/0/1`；`set_track_depth` 为 `-3..3`，附属建筑同步变层 |
| `create_track_segment` | 没有 `depth`，固定地下 |
| 道岔位置 | 0.01–0.99，沿节点的 previous 边 |
| 网络查询 | 最多 5000 节点 |
| 里程票价 | 0–10 |
| 速度 | 0 暂停，最大 10000 |
| 购车 | 只支持 Kayou 231 六节编组，每次 1–40 列 |
| 轨道类型 | 新建固定为 Medium；可改 Tram；High speed 未支持 |

线路代码要带城市前缀，例如 `bj-1`、`nyc-a`，列车编号由它生成。64 位 ID 一律用十进制字符串，不能转成 JavaScript 数字。

## 候车与班表

- `get_station_waiting` 是整座车站的汇总，不分站台。没有有效计时样本时，平均值是 null，不等于没有人等。
- `orders_mode`：0 是自动运行，1 是手动班表。自动生成的班表不能直接编辑。
- 班表订单：`start_time` 是当天的秒数；`days_mask` 周一=1 到周日=64；`repeat_count=0` 表示不限次。
- 修改班表和列车都要先暂停。
- 改派到别的线路不会移动列车。车可能留在原线，挡住别的车。
- 贷款提前偿还额 = 剩余本金 ×（1 + 利率）。
