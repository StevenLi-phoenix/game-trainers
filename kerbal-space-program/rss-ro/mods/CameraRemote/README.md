# CameraRemote

用命令行、MCP 或 HTTP 控制 KSP 镜头，不用点鼠标。只动镜头，不碰飞船和存档；玩家拖动镜头或滚滚轮时，它立即让出。

读档、打开船档、上台、分级、快存这些游戏操作在另一个 mod：[GameRemote](../GameRemote/README.md)（命令行 `tools/ksp_game.py`，端口 5421）。两个 mod 互不依赖，可以只装一个。

支持飞行外景、地图、VAB，能切到舱内视角。没有隐藏界面的功能。

VAB 镜头最远只有 28 米左右，整箭可能装不下，这时返回的 `note` 会说明；飞船装着整流罩时，从外面看不到里面的舱门，朝向看 `state` 里的 `hatches`。

## 用法

命令行（只需要 Python）：

```powershell
python tools/ksp_camera.py state                                     # 当前镜头，每个舱门朝哪边
python tools/ksp_camera.py targets                                   # 能对准什么
python tools/ksp_camera.py set --side hatch --fit                    # 正对舱门，整船入画
python tools/ksp_camera.py set --side sun --dheading 25 --zoom 1.5   # 向阳面偏 25°，拉近
python tools/ksp_camera.py set --target "Jebediah Kerman" --side front --distance 6
python tools/ksp_camera.py set --heading 90 --pitch 10 --duration 5  # 5 秒平滑转过去
python tools/ksp_camera.py set --spin 4                              # 慢慢环绕，stop 停止
python tools/ksp_camera.py set --view map --target Moon --fit
python tools/ksp_camera.py shot view.jpg                             # 截游戏画面，带界面，不抢焦点
```

- 角度是度，距离是米。`--heading` 是镜头看向的方位（free 模式下 0 北、90 东），`--pitch 90` 是从正上方往下看。
- `--side` 是镜头站的位置：`hatch` 舱门，`front` `back` `left` `right` `nose` `tail` 按船身，`sun` 向阳面，`prograde` `retrograde` 按速度，`above` `north` `south` `east` `west` 按地面。加 `--follow` 会一直保持在那一侧。
- `--dpitch` `--dheading` 是增量，可以叠加在 `--side` 上。
- 命令默认等镜头到位才返回，`--no-wait` 不等。

MCP：`uv run tools/ksp_camera.py mcp`，工具有 `camera_state`、`camera_targets`、`camera_set`（到位后直接返回画面）、`camera_stop`、`camera_screenshot`。

HTTP：`http://127.0.0.1:5420/` 下的 `state`、`targets`、`shot`（GET），`set`、`stop`（POST），参数放在网址里，名字和命令行相同。只监听本机，拒绝网页发来的请求。端口在 `GameData/CameraRemote/settings.cfg` 里改，命令行那边设同样的 `KSP_CAMERA_PORT`。

## 安装和编译

不附带编译好的 DLL。先编译：`dotnet build -c Release src`，DLL 生成在 `GameData/CameraRemote/Plugins`。编译前把环境变量 `KspDir` 设成游戏目录（或加 `-p:KspDir="..."`），不设时用标准 Steam 路径。

再把 `GameData/CameraRemote` 复制到游戏的 `GameData`，重启游戏。日志在 `KSP.log`，搜 `[CameraRemote]`。

离线测试：在 `test` 里 `dotnet run -c Release`。
