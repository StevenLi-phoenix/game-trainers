# ETS2LA 插件接口

SCS SDK 不提供周围车辆、红绿灯状态和导航路线。这些来自第三方插件
[ETS2LA/plugin](https://github.com/ETS2LA/plugin)（MIT，© 2024 Dario Wouters）。`ets2bot/ets2la_mem.py` 只读它发布的共享内存。
本仓库不含它的 DLL 和源码。

它和 ETS2LA 桌面程序（Euro-Truck-Simulator-2-Lane-Assist，GPL-3.0）是两个项目，桌面程序没有用到。
`scs-telemetry.dll`（RenCloud/scs-sdk-plugin）也不需要：遥测由本目录的 `ets2auto.dll` 提供。

## 构建

用过的版本是 v1.62.0，提交 `8a78f1509445278ce4448ae150c75121becd1383`，只接受游戏 1.62.*。

```bat
git clone --recurse-submodules https://github.com/ETS2LA/plugin
cd plugin
git checkout 8a78f1509445278ce4448ae150c75121becd1383
git submodule update --init
cmake -B build -A x64
cmake --build build --config Release --target ets2la_plugin
```

把生成的 DLL 复制到 `<游戏目录>\bin\win_x64\plugins\`。`python -m ets2bot.ets2la_mem` 打印读到的内容；插件没加载时退出码为 1。

## 读代码得到的结论（上述提交）

- 它靠特征码在游戏内存里找对象，游戏更新后可能失效。
- 没有网络访问，不写文件。
- 只有一处会写游戏内存：别的程序往 `Local\ETS2LAPluginInput` 写方向或油门时。ets2bot 从不打开这个块。
  ETS2LA 桌面程序会写它，所以两者不要同时运行。
- 后续上游版本加入了 DirectInput 虚表修改和力反馈，这里没有用，也没有评估。

## 共享内存布局

小端、1 字节对齐；四元数顺序 (w, x, y, z)。车辆按到本车的距离从近到远排，空槽全零。

| 块 | 大小 | 内容 |
|---|---|---|
| `Local\ETS2LAPluginStatus` | 6 | i32 版本（1620）、方向是否被接管、加速是否被接管 |
| `Local\ETS2LACameraProps` | 128 | fov、位置（扇区相对）、扇区、四元数、投影矩阵、本车中心 |
| `Local\ETS2LATraffic` | 40 × 174 | 位置、四元数、宽高长、速度 @40、加速度 @44、挂车数 @48、id @50、is_tmp @52、is_trailer @53、3 个挂车 @54（各 40 字节） |
| `Local\ETS2LAParkedVehicles` | 40 × 43 | 位置、四元数、宽高长、id @40、is_trailer @42 |
| `Local\ETS2LASemaphore` | 40 × 48 | 位置、扇区 cx,cz @12、四元数 @16、类型 @32（1 灯，2 闸门）、剩余时间 @36、状态 @40、id @44 |
| `Local\ETS2LARoute` | 6000 × 16 | i64 节点 uid、f32 剩余距离、f32 剩余时间；第一个全零项为结尾 |

- 灯状态：OFF 0、ORANGE_TO_RED 1、RED 2、ORANGE_TO_GREEN 4、GREEN 8、SLEEP 32。
- 闸门状态：CLOSING 0、CLOSED 1、OPENING 2、OPEN 3。

## 使用时要注意

- 车辆、停放车辆、挂车的位置是世界坐标，而且是**包围盒中心**，不是模型原点。
- 红绿灯和相机的位置是扇区相对坐标：绝对值 = `(cx·512 + x, y, cz·512 + z)`。
- 最多 40 个最近对象。车流密集时，实际可见距离由第 40 个对象决定。
- 没有心跳和序号，读到的可能是停更的旧数据，要用自己的遥测判断游戏是否还在运行。
- 路线块只在节点数变化时重写，剩余距离不能当实时值用。
- 不报告其他车辆的转向灯。
- `is_tmp` 标记 TruckersMP 的玩家车辆。本项目不用于联机，见 README。
