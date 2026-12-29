# 第三方代码与来源

本目录自有代码之外的部分如下。

| 部分 | 位置 | 来源 | 许可证 |
|---|---|---|---|
| SCS Telemetry & Input SDK 头文件 | `plugin/sdk/` | SCS Software | MIT 式许可，全文见 `plugin/sdk/sdk_license.txt` |
| CityHash64 v1.0.3 的 Python 移植 | `ets2bot/lanegraph.py` 的 `_ch_*`、`_city64` | [google/cityhash](https://github.com/google/cityhash) | MIT，全文见下 |
| ETS2LA 插件共享内存的字节布局 | `ets2bot/ets2la_mem.py`、`docs/ETS2LA_PLUGIN.md` | [ETS2LA/plugin](https://github.com/ETS2LA/plugin) 的 `src/core.hpp` | MIT，全文见下 |

只作为外部程序使用、代码没有收进来：

| 项目 | 用途 | 许可证 |
|---|---|---|
| [ETS2LA/plugin](https://github.com/ETS2LA/plugin) | 读取周围车辆、红绿灯、导航路线的游戏插件 | MIT |
| [truckermudgeon/maps](https://github.com/truckermudgeon/maps) | 从游戏文件导出地图 JSON | GPL-3.0 |

`lanegraph.py` 里读取 HashFS v2 归档和 sector 文件的代码是自己用 Python 写的，格式事实（字段偏移、条目类型）
参考了 truckermudgeon/maps 的解析器；没有复制它的源码。出生点类型编号参考了
[dariowouters/ts-map](https://github.com/dariowouters/ts-map)（MIT）。

本项目与 SCS Software、ETS2LA、truckermudgeon 都没有隶属关系。

## CityHash

```
Copyright (c) 2011 Google, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
```

## ETS2LA/plugin

```
The MIT License (MIT)

Copyright (c) 2024 Dario Wouters

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```
