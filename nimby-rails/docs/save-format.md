# 存档格式（版本 230）

来自 1.19.10（build 96448163）的存档对比，并阅读自己那份 `NimbyRails.exe` 的读写函数确认。

## 文件头（0x000–0x563）

| 偏移 | 类型 | 含义 |
|---|---|---|
| 0x000 | `NMBY` | 魔数 |
| 0x004 | u16=2, u16=1 | 头版本；第二个值加载时要求为 1 |
| 0x008 | u16, u16, u32 | 游戏版本 19, 10, build |
| 0x010 | u32=230 | 存档格式版本，加载要求 101–230 |
| 0x014 | i64 | 游戏内时间（Unix 秒） |
| 0x01c | i64 | 资金；无限资金模式写 0 |
| 0x024 | u32×5 | 轨道、建筑、车站、列车、线路的记录数 |
| 0x038 | i32×4 | 路网范围，1e-7 度：lon_min, lat_min, lon_max, lat_max |
| 0x048 | i32×4 | 当前视野，1e-7 度 |
| 0x058 | char[128] | 公司名 |
| 0x0d8 | char[1024] | 描述，写存档时清零 |
| 0x4d8 | 32 字节 | 游戏 ID |
| 0x4f8 | 32 字节 | 历史 ID 列表的最后一项 |
| 0x518 | 35 字节 | 轨道数据的 TLSH 摘要，加载不校验 |
| 0x53c | 32 字节 | 压缩后 zstd 帧的 SHA-256 |
| 0x55c | u64 | 正文解压后的长度 |

头后面是单个 zstd 帧，到文件末尾结束。帧头**必须带 content size**，游戏靠它分配缓冲。加载时不比较 SHA-256、长度和计数，`savefile.py` 仍全部重算。

## 正文

- 没有字段标签，按固定顺序排列。整数是 LEB128 varint，有符号的用 zigzag；浮点是小端；字符串是 varint 长度加 UTF-8。
- 对象 ID：`type<<48 | index<<16 | generation`，写入时再做 zigzag，所以直接读 varint 会看到整体左移一位的值。类型：1 轨道，2 车站，3 建筑，4 线路，5 列车，6 时刻表，8 信号。
- 对象表：varint 槽数、逐槽 ID（空槽是负数）、varint 实际记录数、逐条记录，每条以自己的 ID 开头。
- 坐标是 Web Mercator 米（EPSG:3857）。日期是自 1970 年起的天数。颜色是 u32 ABGR。

段顺序：

`tracks stations buildings lines trains schedules scripts signals | motion station_pax train_pax active_tiles accounting simscript tags shell idseq clock company bank rules versioning ui`

`motion`、`station_pax`、`train_pax` 与列车表、车站表一一对应。新增列车或车站时必须同步补记录。

## 时刻

在两份存档的 38 条线上核对过：

- `arr[0] = 0`，`dep = arr + 停站 + 余量`，`arr[i] = dep[i-1] + 区间[i]`；`区间[0]` 是末站绕回首站。
- 一圈时长取不小于原始时长的、604800（一周的秒数）的最小约数，差额平均分给各站。
- 自动巡航速度是列车最高速的 90%，向下取整到 km/h。

线路没有参考列车时，这些时刻都是 0，在游戏里选一次参考列车会重算。
