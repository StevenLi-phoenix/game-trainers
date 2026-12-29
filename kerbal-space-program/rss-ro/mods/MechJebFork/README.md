# MechJeb 补丁：上升参数优化、后台计算空引用

两个补丁，基于 [MechJeb2](https://github.com/MuMech/MechJeb2) `2.15.4.1`（提交 `b07b0b5`）。

**许可：MechJeb2 是 GPL-3.0，这两个补丁是它的衍生内容，按 GPL-3.0 发布，不受本合集根目录的 MIT 覆盖。** 全文见 [LICENSE-GPL-3.0.txt](LICENSE-GPL-3.0.txt)。这里不附带编译好的 DLL。

## ascent-optimizer.patch

在上升窗口（Ascent Guidance）里加一栏，搜最优的上升参数，不用一次次试飞。

1. 飞船在发射台上，打开上升窗口，选好模式、目标高度和倾角。
2. 点“计算最优参数并填入”。几秒后参数自动填好，并列出原来和最优的对比。
3. 照常启用上升自动驾驶。

也可以把动作“优化上升参数”（英文 `Optimize ascent`）放进动作组，kOS 用 `PARTMODULE:DOACTION` 触发 `MechJebCore` 上的同名动作。

- 分级推力、比冲、质量来自 MechJeb；阻力和升力来自 FAR，没有 FAR 时用原版阻力立方体。
- 按 MechJeb 自己的控制律（含攻角限制）模拟整个上升过程，搜出入轨耗费 Δv 最少的参数。
- 经典模式搜转向起始速度、结束高度、最终角度、形状；PVG 模式搜起转速度、俯仰速率。
- 同时检查推力低 2%、阻力高 20% 时能否入轨；最大动压超限会扣分。

局限：飞船当作质点，不检查控制力矩和结构强度；阻力表按起飞时的整船测一次。优化出的参数只在模型里比较过（一枚登月火箭：经典模式 9004 → 8864 m/s，PVG 模式和默认值一样），没有拿去实飞对比。

结果写在 `KSP.log`（搜 `AscentOptimizer`），预测轨迹在 MechJeb 设置目录的 `ascent_optimizer_profile.csv`。

## background-job-race.patch

`BackgroundJob.StartJob` 启动计算后分三次给 `_task` 挂回调，计算完成得太快时 `_task` 已被清空，就抛 `NullReferenceException`。改成用局部变量，并等结果写好才算计算结束。

压力测试（计算瞬间完成的极端情况，各跑 20 秒）：原版 425 万次启动抛 106 万次空引用；修复后 947 万次启动，0 次。

## 打补丁和编译

```powershell
git clone https://github.com/MuMech/MechJeb2.git
cd MechJeb2
git checkout -b ascent-optimizer b07b0b5
git apply <本目录>\ascent-optimizer.patch
git apply <本目录>\background-job-race.patch
dotnet msbuild MechJeb2\MechJeb2.csproj -p:Configuration=Release -p:TargetFrameworkRootPath=<REF> "-p:ReferencePath=<KSP>\KSP_x64_Data\Managed"
```

需要 `packages\JetBrains.Annotations.2023.3.0`（从 NuGet 下载解压）和 .NET Framework 4.8 引用程序集（NuGet 包 `Microsoft.NETFramework.ReferenceAssemblies.net48`，`<REF>` 是它的 `build` 目录）。离线测试：`dotnet run --project AscentOptimizerTest`。

安装：关掉游戏，备份原来的 `GameData/MechJeb2`，再替换 `MechJeb2.dll`、`MechJebLib.dll` 和 `Localization`。用 CKAN 重装或升级 MechJeb 会盖掉改动。
