# kOSNative

让 kOS 调用编译好的算法，换算法不用重启游戏。

kOS 逐条解释脚本，一次落点积分要 0.3–0.9 秒；同样的计算放进来约 0.1 毫秒（.NET 8 离线实测）。这个 mod 只是常驻的外壳，算法在 `Ships/Script/native/<名字>.dll`，文件一变，下次调用自动换成新版；新版加载失败时继续用旧版，原因写进 `KSP.log`。

## 在 kOS 里用

```
local nat is addons:native.
local hit is nat:call("ocean","predict",list(p,w,m,0,2.6,wv,oplan)).   // 同步：库, 函数, 参数
nat:async("ocean","predict",list(...)).        // 放后台线程，上一次没算完时返回 false
local x is nat:latest("ocean","predict").      // 最近一次算完的结果，还没有时是 ""
print nat:age("ocean","predict").              // 这个结果的输入是多少游戏秒以前的
print nat:version("ocean")+" "+nat:functions("ocean").
nat:load("ocean").                             // 立即重新加载，出错会直接报
```

参数和返回值可以是数字、真假、文字、矢量、列表、字典。

## 写算法

```powershell
python tools/native_build.py tools/ocean/native ocean      # 目录里有 .cs 编译成 C#，有 .cpp 用 MSVC 编译成原生 DLL
```

- C#：公开静态类里的 `public static object 名字(object[] 参数)`。数字是 `double`，矢量是 `double[3]`，列表是 `object[]`，字典是 `IDictionary<string, object>`。
- C++：`extern "C" __declspec(dllexport) int 名字(const double* in, int n, double* out, int cap)`，参数按顺序摊平成数字，返回写了几个数，负数表示出错。原生代码崩溃会带走整个游戏。
- 算法只收发普通数据，不能碰 Unity 和游戏对象，这样才能放后台线程。

## 安装和编译

外壳先编译：`dotnet build -c Release src`。编译前把环境变量 `KspDir` 设成游戏目录（或加 `-p:KspDir="..."`），不设时用标准 Steam 路径。再把 `GameData/kOSNative` 复制到游戏的 `GameData`，重启一次；以后只换算法。只有改外壳才要再重启。

编译时引用 kOS（GPL-3.0）的程序集。这里只有自己写的源码；编译结果如果再分发，要按 GPL-3.0 处理。
