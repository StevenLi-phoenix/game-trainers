# 开发文档

踩过的坑和验证方法见 [notes.md](notes.md)。

## 使用前：关闭联网上传

只用于离线单机。Steam 商店页显示两代都只有单人模式（2026-12 查询），没有列出联机、排行榜和 Steam 云。

| 项目 | 情况 | 怎么做 |
|---|---|---|
| 成就 | 两代都有 Steam 成就，自动操作的对局也可能解锁 | 游戏里没有核实到单独的成就开关。Steam 菜单 → 转至离线，可以避免当场上传；离线期间解锁的成就，联网后仍可能同步 |
| 成就（TF2） | 桥从启动参数加载，不算 mod，不会让游戏停发成就 | 游戏配置 `earnAchievementsWithMods` 默认为 false，对局里启用任意 mod 就不发成就。先在菜单里勾选一个 mod，再用 `session.new mods=true` 开局；不加 `mods=true` 会先停用全部 mod |
| 成就（TF3） | 桥装成 mod，但不需要在存档里启用，因此大概率不影响成就（没有实测） | 官方 mod 文档说只启用外观类 mod 时仍发成就。`mod.json` 里的 `cosmetic` 已设为 `false` |
| 云存档 | 商店页没有列出 Steam 云。存档在 Steam 的 `userdata/<账号>/<appid>/local/save` | 不放心可以查看：库 → 右键游戏 → 属性 → 通用；有云存档开关就关掉 |
| Mod 上传 | 工具不会上传任何 mod | 不要把 `tfctl_bridge` 发布到创意工坊或 Mod Hub |

使用前自己备份存档目录。

## 功能与验证范围

| | TF2 | TF3 |
|---|---|---|
| 启动、开局、存档、读档、退出 | 实机通过 | 实机通过 |
| 公路货运整条线：选址、修路、车库、买车、收入入账 | 实机通过 | 实机通过；连接路成功修过一条 |
| 公路客运 | 有命令，没有实机验证 | 能建线；1900 年小地图上一年只有零星乘客 |
| 贷款 | 没有专门命令，用 `ui.*` 点界面 | `loans`、`loan.take`、`loan.repay` 实机通过 |
| 铁路、水运、空运 | 只能看数据，不能建 | 只能看数据，不能建 |
| 战役 | 建造和购买由程序拒绝 | 同左 |

测试版本：TF2 build 35924，TF3 build 40464。没有用它打完过一整局。收录时改过 `mod.json` 的 `cosmetic`、数据缺失时的提示和生成脚本，这些改动只做过离线测试，没有再进游戏验证。

## 对游戏环境的影响

- 不注入进程，不改游戏安装目录，不往存档里加 mod。TF3 会在用户 mod 目录放一个 `tfctl_bridge`，不用时手动删掉。
- 启动时给 `settings.lua` 和 `profile.lua` 留一份，`stop` 之后还原，菜单里的 mod 勾选、地图大小和“继续”指向都不变。直接结束进程的话，下次 `start` 会先还原。
- TF2 会把带点号的 mod 参数名写成非法 Lua，下次启动弹“加载设置文件时发生错误”并丢设置。启动工具发现时只补引号，原文件留在旁边的 `.settings.lua.bak.*`。
- 存档名强制加 `tfctl_` 前缀，不会覆盖你自己的存档。

## 目录

| 路径 | 内容 |
|---|---|
| `bridge/` | 游戏内的 Lua。`boot` 引导和通信；`compat` 两代差异；`world` 数据；`net`、`road` 路网与修路；`build` 建站；`lines` 线路车辆；`session` 会话；`ui2` TF2 界面；`tf3` TF3 专用；`tf3_mod/` TF3 的 mod 外壳 |
| `client/tfctl/` | Python 客户端：通信、启动退出、规划、CLI、MCP、规则查询 |
| `client/tests/` | 离线测试 |
| `tools/` | 抽取脚本、生成配方、截图 |
| `docs/` | [经验](notes.md)、[边界](integrity.md)、[TF2 规则](rules-tf2.md)、[TF3 规则](rules-tf3.md) |

运行时另外生成 `ipc/`（TF2 信箱、设置快照）和 `logs/`（命令记录、截图）。

## 测试

不需要游戏：

```powershell
python client/tests/test_logic.py
uv run --with lupa python client/tests/test_bridge.py
```

前者检查设置修复、信箱编码和线路规划，后者用 Lua 5.2 编译全部桥模块并跑一遍收发。
