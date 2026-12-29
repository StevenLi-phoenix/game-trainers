# NIMBY Rails 存档工具

读写 `.nimbyrails5` 单机存档的 Python 脚本：解开和重打包、解析并改写轨道 / 车站 / 信号 / 线路 / 列车 / 时刻表、由真实线路生成轨道几何，以及借用游戏自身的代码做离线校验。

适用 **1.19.10（build 96448163）、存档格式 230**。其他版本先用副本试往返。

| 文件 | 作用 |
|---|---|
| `savefile.py` | 存档外壳：文件头、zstd、SHA-256、计数 |
| `h.py`、`nr.py`、`trk.py` | 基础读取器；轨道和车站的读写 |
| `sec_sig.py` | 信号表读写，喉部信号模板 |
| `sec_lts.py` | 线路、列车、时刻表、脚本的读写和构造 |
| `sec_emu.py`、`sec_tree.py` | 用 unicorn 执行游戏的反序列化函数，得到带类型名的字段流 |
| `sec_tail.py` | 切分整份正文，补齐新增列车和车站的运行时记录 |
| `sec_validate.py` | 离线校验：跑游戏自己的载入检查 |
| `gen.py` | 由线路坐标拟合轨道节点 |
| `q.overpass` | 从 OpenStreetMap 获取线路的查询示例 |
| `install.py` | 备份原档后写入新档 |

格式说明见 [docs/save-format.md](../docs/save-format.md)，经验见 [docs/notes.md](../docs/notes.md)。

## 使用

```
uv venv && uv pip install zstandard numpy unicorn pefile
python savefile.py 存档副本.nimbyrails5     # 往返检查
python nr.py 存档副本.nimbyrails5           # 轨道、车站往返
python sec_sig.py 存档副本.nimbyrails5      # 信号往返
python gen.py lines.json geom.pkl           # 生成几何
python install.py 原档 新档 原档的sha256    # 写入
python tests/test_synthetic.py              # 不需要存档的测试
```

只在存档副本上操作。写入前退出游戏或回主菜单；`install.py` 会在原档旁边留一份备份。

### 离线校验

设环境变量 `NIMBY_EXE` 指向自己的 `NimbyRails.exe`，运行 `python sec_validate.py 存档`。函数地址写死在脚本里，**对 2026-12-27 更新后的 exe 已经失效**，表现为内存读取错误。换版本要自己重新找地址。仓库不含游戏程序或反汇编。

### 线路几何的输入

```json
{"lines": [{"ref": "1", "name": "1号线", "name_en": "Line 1", "colour": "#c23a30", "mode": "subway", "loop": false,
  "directions": [{"path": [[39.90, 116.30], [39.91, 116.32]],
                  "path_tags": [{"i0": 0, "i1": 1, "tunnel": true}],
                  "stops": [{"name": "甲站", "lat": 39.90, "lon": 116.30, "dist_m": 0}]}]}]}
```

`path` 是连续的纬度、经度折线，`path_tags` 标出隧道、桥梁或 `layer` 的下标范围。用 `q.overpass` 取到的原始数据要自己拼成这个格式。仓库不附带地图数据；OpenStreetMap 数据按 [ODbL](https://www.openstreetmap.org/copyright) 授权，使用时要署名“© OpenStreetMap contributors”。

没有收录把几何装配进某个具体存档的脚本：它依赖个人存档里的轨道模板。
