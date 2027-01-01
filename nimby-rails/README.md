# NIMBY Rails：运行时 MCP 与存档工具

两套互相独立的工具，都只适配 **1.19.10（build 96448163）**：

| 目录 | 类别 | 作用 |
|---|---|---|
| [`mcp/`](mcp/) | MCP 服务端 | 附加到正在运行的游戏，通过游戏自己的命令队列建轨道、车站、线路，买车，排班，读候车人数 |
| [`save/`](save/) | 存档工具 | 离线读写 `.nimbyrails5`：解析、改写、几何生成、离线校验 |

游戏在 2026-12-27 更新过。MCP 按 exe 的 SHA-256 核对版本，不匹配就拒绝附加；存档离线校验用的函数地址也已失效。**两者在更新后的版本上能否使用没有验证**，要用就得重新适配。

经验见 [docs/notes.md](docs/notes.md)。MCP 的早期完整工程（含各条线路的专用脚本和规划数据）在 [nimby-runtime-mcp](https://github.com/StevenLi-phoenix/nimby-runtime-mcp)，这里只收通用部分。

## 使用前：关闭联网上传

游戏支持在线合作、Steam 创意工坊和 Steam 云存档。

- **联机**：只在自己的单人存档里用，不要加入或开设合作房间。这些工具没有在多人会话里测试过。
- **Steam 云**：Steam 库 → 右键游戏 → 属性 → 通用，关掉云存档，否则改过的存档会上传。
- **创意工坊**：不要上传用工具改过的内容来冒充手工作品。
- 用 Steam 菜单里的“转至离线”运行。游戏自身是否上传统计数据没有核实。

## 许可与致谢

- 自己写的内容用 [MIT](../LICENSE)。
- `save/q.overpass` 查询到的 OpenStreetMap 数据按 ODbL 授权；仓库不含地图数据。
- 策划与监制：[StevenLi-phoenix](https://github.com/StevenLi-phoenix)。
- 代码与文档：大部分由 AI 编程助手编写，提交记录没有写明型号。整理和经验文档：Claude Opus 5.6。
