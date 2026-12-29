# 星舰高空尾焰

SEP 的猛禽尾焰模板在大气稀薄后把亮度乘到 0：约 15 公里以上火焰逐渐熄灭，真空里喷管亮着却没有火。这个补丁补上高空和真空那一段。

- 真空猛禽换成 Waterfall 自带的 `waterfall-methalox-upper-raptor-1`，尺寸与 RO 的 `ROE-RaptorVac` 相同。
- 海平面猛禽和超重发动机组保留 SEP 的低空尾焰，另叠一层只在稀薄空气里亮的模板。超重外圈 20 台、中圈 8 台各合成一股大火焰，中间 5 台单独画。
- 只改画面，不影响推力和油耗。

`Templates.cfg` 由 `build.py` 从你安装的 Waterfall 模板生成，不随仓库提供。设好 `KSP_DIR` 后运行 `python build.py --install`，重启游戏生效。删掉 `GameData/StarshipPlumes` 即恢复。
