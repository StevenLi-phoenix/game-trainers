# 地球城市灯光

替换 RSS-Volumetrics 自带的城市灯光贴图，解决灯光与海岸线错位、整片一个亮度的问题。

- 错位原因：EVE 的 `FastMath.cginc` 用近似反正切算经度，最多偏 0.086°。佛罗里达、洛杉矶、北京、东京的灯光会偏约 7 km。贴图数据和 RSS 地形本身是对齐的。
- 做法：`build.py` 用 NASA Black Marble 2016 的 500 m 灰度分块（A1–D2，下载地址见 https://visibleearth.nasa.gov/images/144897/earth-at-night-black-marble-2016-grayscale-maps ）生成 16384 × 8192 的 DXT5 贴图，并按同一公式反向偏移。规格与原贴图相同，不增加显存。
- 离线核对：按 EVE 的公式取样，落在海里的灯光亮度，佛罗里达从 9.6% 降到 1.7%，洛杉矶 10.0% → 0.5%，东京 12.0% → 1.7%，上海 10.7% → 3.2%。
- 街道纹理密度从 100 调到 300，每块纹理约 33 km。
- 安装：把 `GameData/EarthCityLights` 复制到 游戏的 `GameData`，再把生成的 `EarthCities.dds` 放进其中的 `PluginData`。贴图约 179 MB，不随仓库提供。
- 撤回：删掉 `GameData/EarthCityLights`。
- 只做过离线核对，没有在游戏里看过效果。
- 灯光数据：NASA Earth Observatory（Black Marble 2016）。`fast_atan2` 的公式和系数来自 EVE 的 `FastMath.cginc`（MIT，Copyright (c) 2013 Ryan Bray, 2018-2019 Warwick Allison，https://github.com/LGhassen/EnvironmentalVisualEnhancements ）。
