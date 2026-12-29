# kOS 1.6.0.1 补丁：惯量坐标系、零件温度读数

基于 [kOS](https://github.com/KSP-KOS/KOS) 1.6.0.1（提交 `d4388439`）。

**许可：kOS 是 GPL-3.0，这两个补丁是它的衍生内容，按 GPL-3.0 发布，不受本合集根目录的 MIT 覆盖。** 全文见 [LICENSE-GPL-3.0.txt](LICENSE-GPL-3.0.txt)。这里不附带编译好的 DLL。

- `fix-findmoi-frame.patch`：官方 1.6.0.1 的 `SteeringManager.FindMoI()` 把每个部件自身的滚转惯量和偏航惯量弄反了。细长火箭的滚转增益会大几十倍，舵量左右来回打；一枚猎鹰九号构型上量到约 2.5 Hz。补丁只改这一处。上游记录是 [issue 3167](https://github.com/KSP-KOS/KOS/issues/3167)，上游的修复是 [PR 3201](https://github.com/KSP-KOS/KOS/pull/3201)（整理本文档时还没合并）。官方发布带修复的版本后，换回官方版即可。
- `part-temperature.patch`：给零件加五个只读字段 `TEMPERATURE`、`MAXTEMPERATURE`、`SKINTEMPERATURE`、`SKINMAXTEMPERATURE`（开尔文）和 `CONVECTIONFLUX`（kW）。`tools/ocean/heat.ks` 用它们记录过热；没打补丁时 heat.ks 自动跳过采集。

## 编译和安装

```powershell
git clone https://github.com/KSP-KOS/KOS.git
cd KOS
git checkout -b rss-fixes d4388439
git apply <本目录>\fix-findmoi-frame.patch
git apply <本目录>\part-temperature.patch
dotnet build src\kOS\kOS.csproj -c Release "-p:SolutionDir=$PWD\" -p:SolutionName=kOS "-p:KSPBT_GameRoot=<KSP>" -p:KSPBT_ModVersion=1.6.0.1
```

产物是 `Resources\GameData\kOS\Plugins\kOS.dll`。关掉 KSP，备份原文件，只替换这一个 DLL。如果你的游戏副本和原安装用硬链接共享文件，先写成新文件再改名顶替，直接覆盖会连原安装一起改掉。用 CKAN 重装 kOS 会盖掉改动。
