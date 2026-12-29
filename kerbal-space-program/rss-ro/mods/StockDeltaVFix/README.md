# StockDeltaVFix

修正 RO / RealFuels 下原版界面显示的错误 Δv。

原版的算法不认识 RealFuels 的推进剂，分级栏和总计会差很多。这个 mod 保留原版界面，把数值换成 MechJeb 的计算结果：

- 分级栏每一级的 Δv 和总计
- 展开面板里的推重比、比冲、推力、质量、燃烧时间
- 导航球旁的预计点火时间（它用同一批数据）

飞行中和 VAB 里都有效。船上没有 MechJeb 时保持原版数值；运行中出错时先显示原版数值，3 秒后自动重试，并在 `KSP.log` 里留下 `[StockDeltaVFix]` 记录。

飞行中“海平面”一栏显示的是当前气压下的值。

飞行中“当前”一栏：最下面、正在用的一级按当前气压算，还没点火的上面级按真空算，所以上升时总计只会随燃料消耗下降。

原版存着两份分级数据轮流重算，还会自己重加总计。这个 mod 两份都写，并在界面读取之前换回各级和总计的数值，避免几组数来回跳。原版还会把“当前”Δv 再按气压折算一遍，这一步也会被换回。

需要：MechJeb2、Harmony（KSPCommunityFixes 会带上）。`settings.cfg` 里的 `DELTAV_CALCULATIONS_ENABLED` 要保持 `True`。

编译：`dotnet build -c Release src`。编译前把环境变量 `KspDir` 设成游戏目录（或加 `-p:KspDir="..."`），不设时用标准 Steam 路径。

安装：编译后把 `GameData/StockDeltaVFix` 复制到游戏的 `GameData`，重启游戏。

编译时引用 MechJeb2（GPL-3.0）和 Harmony（MIT）的程序集。这里只有自己写的源码；编译结果如果再分发，要按 GPL-3.0 处理。

离线测试：在 `test` 里 `dotnet run -c Release`。
