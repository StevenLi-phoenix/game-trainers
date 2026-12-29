# 海上回收船

用 Kerbal Konstructs 把 GravityIssue 的 ASOG（A Shortfall of Gravitas）模型作为固定平台放在大西洋。它是静态建筑：不受浮力影响，不晃、不漂，也不能开动。

- 依赖（CKAN）：`KerbalKonstructs` v1.12.3.0、`CustomPreLaunchChecks` 1.8.1.1、`GravityIssue` 1.0.1（MIT，作者 LHsixwhite）。
- 安装：把 `GameData/DroneShip` 复制到 游戏的 `GameData`。
- 改船位，三种办法：
  - 命令行：`python tools/ksp_game.py platform DroneShip --lat 纬度 --lon 经度 --heading 朝向`，不用重启，重启后回到配置文件里的位置。
  - 游戏内：飞行场景按 Ctrl+K 打开 Kerbal Konstructs 编辑器，在 Group Editor 里改 `DroneShip` 组的经纬度、高度和朝向，`Save&Close` 写回配置，不用重启。
  - 改文件：编辑 `GameData/DroneShip/DroneShip.cfg` 的 `RefLatitude`、`RefLongitude`、`Heading`，重启游戏生效。
  - 以上按 Kerbal Konstructs 的源码写，没有逐项实测。
- 尺寸：模型主体 63.3 × 30.6 m，按 1.45 倍放大到约 91.8 × 44.4 m（按模型网格计算）。甲板约在海平面以上 3.6–4.35 m：站在船上的一级两次读档，参考点海拔分别是 46.06 和 46.80 m，雷达高度都是 42.45 m。海拔读档后会变，着陆按雷达高度算。
- 实测：把落稳的一级放上甲板，四腿接地，游戏时间约 19 分钟没有滑动或倾倒。另有一级从空中飞下来落上去，程序见 `tools/ocean`。
- `RelativePosition` 写成全零时 Kerbal Konstructs 会当成没填，平台不出现，所以填了 `0,0.001,0`。
- 信号：离地面站太远，海平面上收不到。靠三颗地球同步中继星补上，程序见 `tools/relay/relaynet.ks`。
- 现在的位置 28.4044°N, 74.2415°W 按 `tools/ocean` 的弹道算出，长边顺着飞行方向。
