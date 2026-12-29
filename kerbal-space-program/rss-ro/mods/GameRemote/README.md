# GameRemote

用命令行、MCP 或 HTTP 操作 KSP 自己的按钮和选项，不用鼠标、不用截屏。从主菜单读档、进车间、上台、飞行、快存快读，到回收和回航天中心，都能用命令完成。

走的是游戏自己的入口和检查：按钮灰着、存档规则不允许、没有控制能力时，命令同样会被拒绝，并说明原因。没有作弊功能，也碰不到作弊菜单。游戏在后台时照样能用。

镜头和截图在 [CameraRemote](../CameraRemote/README.md)。两个 mod 互不依赖。

## 一趟飞行

命令行只需要 Python：

```powershell
python tools/ksp_game.py saves                        # 主菜单里列出存档
python tools/ksp_game.py load my-save                  # 读档，进航天中心
python tools/ksp_game.py crafts falcon                # 找船档
python tools/ksp_game.py craft "Falcon 9 Apex"        # 进车间打开
python tools/ksp_game.py stages                       # 看分级、Δv、推重比
python tools/ksp_game.py launch                       # 上发射台
python tools/ksp_game.py control --sas on --throttle 1
python tools/ksp_game.py stage                        # 点火
python tools/ksp_game.py flight                       # 高度、速度、轨道、资源
python tools/ksp_game.py warp --for 600               # 自动加速 600 秒
python tools/ksp_game.py quicksave before-burn
python tools/ksp_game.py quickload before-burn --confirm
python tools/ksp_game.py recover --confirm            # 落地停稳后回收
python tools/ksp_game.py scene spacecenter            # 不回收，直接回航天中心
```

全部命令和参数看 `python tools/ksp_game.py --help`，单条看 `<命令> --help`。

## 要知道的几件事

- **先看 `game`。** 它返回现在的场景、能不能保存、时间加速状态和正在显示的弹窗。换场景的命令会等到新场景就绪再返回，最多 3 分钟，`--no-wait` 不等。
- **`--confirm`**：会丢进度、覆盖或删除东西的命令（读档、快读、退回、回收、终止、覆盖存档或船档、放弃没保存的改动、改难度）不加它就不执行，只返回会造成什么影响。
- **弹窗**会随命令的结果返回，带标题、文字和按钮，用 `click 按钮文字` 按掉。例如 `launch` 遇到发射前警告时，看完再 `click` 继续或取消。
- **屏幕上的其他按钮**用 `ui 关键字` 列出，`click` 按下；滑块、开关、输入框用 `click 目标 --value 值`。几个按钮同名时会列出候选，用 `id:` 编号指定。右侧工具栏用 `apps` 和 `app`。
- **零件右键菜单**：`parts 关键字` 找零件编号，`part 编号` 列出按钮（buttons）、可调项（tweaks）、读数（readings）和动作（actions），`press` 按按钮，`tweak` 改可调项。从此处控制就是按指挥舱或对接口的那个按钮：`press 编号 MakeReference`。
- **mod 自带的特殊控件**（如 B9 的燃料切换）改不了时，`window 编号` 打开真正的右键菜单，再用 `ui`、`click` 操作。
- **地面设施**：`platform` 列出 Kerbal Konstructs 的设施，`platform DroneShip --lat 28.4 --lon -74.2` 挪动它。飞行途中不能挪；重启后回到配置文件里的位置。
- **设置**：`settings` 列出，`set-setting` 修改。只有游戏设置界面里有的能改，其余只读。`difficulty` 是存档难度，开局后锁定的项只读。

做不到的：各 mod 自绘的窗口（MechJeb、kOS 等，用它们自己的接口）、在车间里拖放零件、转移乘员和科学数据（要在画面里点目标零件，按下后会自动取消，免得操控被锁住）、退出游戏。

## MCP 和 HTTP

MCP：`uv run tools/ksp_game.py mcp`，名字用 `ksp-game`。两个工具：`game_query` 只看不改，`game_action` 会改变游戏；都是给 `command` 和 `args`，命令和参数与命令行相同。

HTTP：`http://127.0.0.1:5421/<命令>?参数=值`，只读命令用 GET，其余用 POST，开关用 `true` / `false`。只监听本机，拒绝网页发来的请求。端口在 `GameData/GameRemote/settings.cfg` 里改，命令行那边设同样的 `KSP_GAME_PORT`。

## 安装和编译

不附带编译好的 DLL。先编译：`dotnet build -c Release src`，DLL 生成在 `GameData/GameRemote/Plugins`。编译前把环境变量 `KspDir` 设成游戏目录（或加 `-p:KspDir="..."`），不设时用标准 Steam 路径。

再把 `GameData/GameRemote` 复制到游戏的 `GameData`，重启游戏。每条会改变游戏的命令都在 `KSP.log` 留一行，搜 `[GameRemote]`。

离线测试：设好 `KSP_DIR`（游戏目录），在 `test` 里 `dotnet run -c Release`，会核对命令行和 mod 的命令表一致，以及用到的游戏内部函数都还在。HTTP、JSON 等公用代码链接编译自 `../CameraRemote/src`，改动时两边都要编译和测试。
