# NIMBY Rails：MCP 控制器和存档工具

两套互相独立的工具，都只适配 **1.19.10（build 96448163）**：

| 目录 | 作用 |
|---|---|
| [`mcp/`](mcp/) | 附加到正在运行的游戏，建轨道、车站、线路，买车，排班，读候车人数 |
| [`save/`](save/) | 离线读写 `.nimbyrails5`：解析、改写、几何生成、校验 |

安装和用法见各目录的 README。早期完整工程在 [nimby-runtime-mcp](https://github.com/StevenLi-phoenix/nimby-runtime-mcp)，这里只收通用部分。

## 限制

- 2026-12-27 更新后的游戏版本没有验证过。MCP 会核对 exe 的 SHA-256，不匹配就拒绝附加；存档校验用的函数地址已失效。
- 只在自己的单人存档里用，不要进合作房间，也不要把改过的内容上传到创意工坊。
- 先关掉 Steam 云存档，否则改过的存档会上传。

[经验](docs/notes.md)

## 许可

- 自己写的内容用 [MIT](../LICENSE)。
- `save/q.overpass` 查询到的 OpenStreetMap 数据按 ODbL 授权；仓库不含地图数据。
