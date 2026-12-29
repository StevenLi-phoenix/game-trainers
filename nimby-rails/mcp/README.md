# NIMBY Rails Runtime MCP

让 MCP 客户端直接操作运行中的 NIMBY Rails：建轨道和车站、设线路、买车、排班、读候车人数。操作经 Frida 送进游戏自己的命令队列，走游戏的建造检查和扣款，不改资金，不点屏幕，也不编辑存档。

```
MCP 客户端 ── stdio ── server.py ── Frida ── bridge.js / operations.js ── 游戏命令队列
```

## 安装和启动

需要 Windows、Python 3.11+、[uv](https://docs.astral.sh/uv/) 和 NIMBY Rails 1.19.10.5bfaea3。依赖：frida、pefile、capstone、mcp。

```powershell
uv sync --locked
$env:NIMBY_EXE = "你的游戏目录\NimbyRails.exe"   # 装在默认 Steam 目录时可省略
uv run python server.py
```

`server.py` 是 stdio 服务，要由 MCP 客户端启动。客户端配置示例：

```json
{"mcpServers": {"nimby": {"command": "uv", "args": ["run", "--directory", "<本目录路径>", "python", "server.py"]}}}
```

先载入目标世界。第一次调用工具时才附加游戏；空闲 30 秒自动安全断开，下次调用再连。

脚本批处理可以用一个常驻客户端，免得反复附加：

```powershell
uv run python mcp_session.py                        # 常驻
uv run python session_call.py runtime_status        # 另一个终端里提交，默认只打印摘要，--full 打印全部
```

## 工具概览

| 类别 | 主要工具 |
|---|---|
| 状态 | `runtime_status`、`set_simulation_speed`、`get_company_loans` |
| 读取 | `get_track_network`、`get_nearby_track_nodes`、`get_line`、`get_station`、`list_trains`、`get_station_waiting` |
| 建轨 | `create_platform`、`extend_track`、`connect_track_endpoints`、`create_track_branch`、`set_track_depth` |
| 几何 | `edit_blueprint_track_geometry`、`calculate_track_tangents`、`sample_track_curve`、`get_track_build_checks` |
| 建造 | `build_selected_blueprints`、`build_all_blueprints` |
| 运营 | `create_line`、`add_line_stop`、`set_line_name`、`purchase_six_car_trains`、`create_schedule`、`append_schedule_order` |

完整列表和参数以 [server.py](server.py) 为准，用法和限制见 [docs/usage.md](docs/usage.md)。

## 安全设计

- 只认一个 exe 哈希，版本不符就拒绝附加。
- 跨进程锁保证同时只有一个适配器。
- 修改后读回核对，没核对上就报错。超时按“结果未知”处理，**不自动重试**，避免重复建造或购车。

## 测试

```powershell
uv run python -m unittest discover -s tests -v
```

测试不需要游戏。换游戏版本时，`inspect_binary.py` 可以从你自己的 exe 里列出命令类的 RTTI 和虚表位置，帮助重新定位函数。`bridge.js` 只含函数偏移和结构字段的偏移，不含游戏代码。
