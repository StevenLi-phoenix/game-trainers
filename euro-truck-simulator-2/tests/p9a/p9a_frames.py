"""Screen frames for the P9a flows.

RECORDED frames are OCR readings of the recordings in tmp/ets2 (`screens.read_image`, boxes in
game pixels of the 2560x1440 frame; scripts and outputs in tmp/p9a: ocr1.txt ... ocr3.txt),
copied line for line, garbling included. "full" = the reading resampled to the frame size, "half" = the
half-size recording read as stored.

Button rectangles were measured on the same recordings by colour flood fill (tmp/p9a/buttons.py).

SCRIPTED frames (no recording exists) are marked as such; their strings are the ones the legacy helpers
matched (ui.py, deliver.py) and their positions are arbitrary.
"""
from __future__ import annotations

from p9a_game import L

# ------------------------------------------------------------------ RECORDED
# novehicle.png, full reading (classify: NO_VEHICLE). 是/否 are not read.
NO_VEHICLE = [
    L("猫凤", 386, 20, 38, 18), L("+ 新升可用 ！", 196, 160, 156, 34), L("厶新桌面背景可用 ！", 174, 288, 218, 18),
    L("没有车辆", 1228, 486, 104, 24),
    L("你无法在世界各地自由穿梭 ， 因为你目前无车可用 ！ 你可以岣买一辆 ， 或者从你的车队", 902, 660, 756, 20),
    L("中取出一辆 。", 1226, 690, 106, 18), L("你现在想进行一次怏速任务吗 ？", 1146, 746, 268, 20),
    L("内容目", 1616, 1370, 56, 18), L("媒体", 1788, 1370, 38, 18), L("系统", 1942, 1370, 38, 18),
]
NO_VEHICLE_YES_RECT = (1080, 900, 1240, 948)
NO_VEHICLE_NO_RECT = (1320, 900, 1480, 948)

# quit.png, full reading (classify: QUIT_CONFIRM, the desktop behind it). 是/否 are not read.
QUIT = [
    L("女舰", 814, 20, 56, 18), L("利润 ／ 七天 ：", 792, 48, 108, 18), L("廴快速任务进行中 。", 160, 168, 230, 20),
    L("目的地加来 〔 F 〕", 158, 280, 140, 20), L("驾驶", 578, 1368, 38, 18), L("任务", 734, 1368, 38, 18),
    L("寻航", 884, 1368, 38, 18), L("联运", 1034, 1368, 38, 18), L("退出游戏", 1228, 484, 104, 24),
    L("你的游戏进度会自动保存 。", 1166, 674, 228, 20), L("你真的要退出吗 ？", 1204, 730, 150, 20),
    L("事业", 1186, 1368, 38, 18), L("堆修保养", 1466, 1368, 78, 18), L("内容目录", 1616, 1368, 76, 18),
    L("媒体", 1786, 1368, 38, 18), L("系缜", 1942, 1368, 38, 20),
]
QUIT_YES_RECT = (1080, 900, 1240, 946)

# dlg2.png, full reading (classify: DESKTOP; no job).
DESKTOP = [
    L("魔女譎", 792, 20, 58, 20), L("利 / 七天 ：", 792, 48, 108, 20), L("C37 01", 918, 48, 80, 18),
    L("+ 新升可用 ！", 196, 160, 156, 34), L("厶新桌面背景可用 ！", 172, 288, 218, 18), L("骘驶", 580, 1368, 38, 20),
    L("e29 · 156", 1998, 34, 82, 20), L("周四 3 ： 56", 2250, 34, 90, 20), L("任务", 734, 1368, 40, 20),
    L("联运", 1034, 1368, 38, 20), L("事业", 1186, 1368, 38, 20), L("公司", 1336, 1368, 38, 20),
    L("雏修保养", 1466, 1368, 78, 20), L("内容目录", 1616, 1368, 78, 20), L("媒体", 1786, 1368, 40, 20),
    L("系统", 1942, 1368, 38, 20),
]
# now.png, full reading (classify: DESKTOP; the quick-job panel, garbled; 任务 read as 任).
DESKTOP_JOB = [
    L("猫风", 386, 20, 40, 18), L("怯速任旁进行中 。", 244, 168, 148, 20), L("货沙子 （ 25 吨 〕", 156, 222, 160, 22),
    L("出地 ： 兰斯 (F)", 156, 250, 142, 22), L("目的地 ： 布鲁尔 (B)", 158, 278, 182, 22),
    L("延迟 ： 十 1 时 3 分", 156, 308, 140, 18), L("任旁收入 ： €2 ， 6", 156, 336, 136, 20),
    L("+ 新升级可用 ！", 196, 414, 156, 34), L("骘驶", 580, 1368, 38, 20), L("事业", 1186, 1368, 38, 20),
    L("公司", 1336, 1368, 38, 20), L("雏修保养", 1466, 1368, 78, 20), L("内容目录", 1616, 1368, 78, 20),
    L("媒体", 1786, 1368, 40, 20), L("系统", 1942, 1368, 38, 20), L("任", 734, 1368, 20, 20), L("联运", 1034, 1368, 38, 20),
]
# The desktop fading out after the 驾驶 click. P12 read 25 lines before the click and 24, then 20 after it
# (data/events/run_20261125_220636.jsonl: reads started +0.00 s and +0.39 s after the click; counts only,
# the texts are not logged). SCRIPTED from dlg2.png's reading: lines of the top area vanish first, and the
# bottom bar (with the DESKTOP signature line 内容目录) keeps its text and box. That is the case P7's busy /
# idle facet reads as idle (it compares the signature lines only; no pixels on DESKTOP).
DESKTOP_FADE1 = DESKTOP[1:]
DESKTOP_FADE2 = DESKTOP[5:]
# Desktop bottom-bar tiles: label centres of dlg2.png; a click within half a pitch of the label centre
# and inside the bar hits the tile.
TILE_PITCH = (1806 - 599) / 8
TILE_Y = (1300, 1440)


def tile_rect(cx: float) -> tuple[float, float, float, float]:
    return (cx - TILE_PITCH / 2, TILE_Y[0], cx + TILE_PITCH / 2, TILE_Y[1])


DRIVE_TILE = tile_rect(599)
SYSTEM_TILE = tile_rect(1961)

# sleep4.png, full reading (classify: SLEEP_DIALOG); 确认 and 取消 read.
SLEEP4 = [
    L("周三 11 ： 53", 788, 526, 114, 24), L("当蘸", 810, 554, 34, 18), L("皂状态", 852, 684, 54, 18),
    L("回强制休惠", 790, 746, 116, 30), L("运綸状态", 832, 822, 74, 18), L("11 时 0 分以内", 1182, 752, 116, 18),
    L("+ 时 S9 分", 1184, 822, 104, 18), L("确认", 1074, 914, 48, 26), L("周三 20 ： 53", 1652, 526, 124, 24),
    L("休黠菜间", 1660, 554, 110, 18), L("已充分侏 e", 1686, 684, 92, 18), L("存在超时卪", 1666, 822, 90, 18),
    L("取消", 1434, 914, 48, 26),
]
# now2.png, half reading (classify: SLEEP_DIALOG); 确认 NOT read, 取消 read as @取消.
NOW2 = [
    L("周五 13 ： 53", 786, 526, 118, 24), L("当间", 810, 554, 70, 18), L("铉息状杏", 832, 684, 74, 18),
    L("[ 叫强休黑", 792, 748, 114, 28), L("状态", 870, 822, 36, 18), L("9", 1264, 516, 32, 46),
    L("11 时 0 分以内", 1184, 754, 114, 18), L("3 时 2 分", 1204, 822, 86, 18), L("0", 1418, 536, 42, 24),
    L("@取消", 1416, 912, 86, 32), L("周五 22 ： 53", 1652, 526, 124, 24), L("钸结菜河", 1660, 554, 110, 18),
    L("已充俅息", 1688, 684, 90, 18), L("存在超时", 1666, 822, 74, 18),
]
SLEEP_CONFIRM_RECT = (926, 904, 1270, 952)
SLEEP_CANCEL_RECT = (1286, 904, 1630, 952)

# svc.png, full reading (classify: ROAD_ASSIST).
SVC = [
    L("拖至服务中心", 820, 230, 120, 20), L("拖上道路", 1000, 232, 78, 18), L("服务和调整", 1216, 54, 130, 24),
    L("紧急加油", 1162, 232, 78, 18), L("调整挂车", 1480, 232, 78, 18), L("弃用挂车", 1642, 232, 78, 18),
]
# f7b.png, half reading (classify: ROAD_ASSIST_CONFIRM); the title 确认, 你同意吗 and 是/否 are not read.
F7B = [
    L("拖服勞中心", 820, 232, 120, 18), L("服务和调整", 1214, 54, 132, 24), L("拖上谚路", 1000, 232, 80, 18),
    L("服务可以把你和阼的车带到壘近的上 。 这将花费 167 抖时纨", 980, 650, 642, 20),
    L("〔 用将由的雇主承刊", 1174, 678, 212, 20),
]
F7B_YES_RECT = (1080, 900, 1240, 946)
F7B_NO_RECT = (1320, 900, 1480, 946)

# jobpanel.png, full reading (classify: CURRENT_JOB).
JOBPANEL = [
    L("台 》 当前任务", 252, 28, 162, 32), L("英国", 288, 112, 38, 18), L("出发地", 1622, 856, 58, 18),
    L("目的地", 1622, 904, 58, 18), L("任务收入", 1622, 1000, 78, 20), L("废金属", 1952, 108, 72, 24),
    L("放弃", 1964, 1296, 50, 24), L("继续运输", 1938, 1362, 100, 24),
    L("斯特拉斯堡 〔 F 〕 / Trameri", 2128, 854, 230, 22), L("伯尔尼 ()H 〕 / RT Log", 2158, 902, 200, 24),
]
GIVE_UP_RECT = (1964, 1296, 2014, 1320)

# dlg1.png, full reading (classify: RESULTS).
RESULTS = [
    L("任务完成", 1230, 82, 104, 24), L("姗姗来迟", 1226, 216, 108, 26), L("废旧纸箱已自巴黎运抵加来 。", 1114, 326, 336, 24),
    L("行驶里程 ：", 932, 384, 88, 20), L("报酬", 642, 610, 38, 20), L("总计", 642, 1084, 40, 20),
    L("157 XP", 1756, 1084, 66, 18), L("现在显示结果", 1206, 1306, 150, 26),
]
SHOW_RESULTS_RECT = (1206, 1306, 1356, 1332)

# tmp/p7/live/screen_now.png (the desktop's 3D garage background, its UI faded out after idle):
# no line read at either scale (tmp/p9a/ocr_screen_now.py); classify(PAUSED) = PAUSE_EMPTY.
FADED = ()
# The same faded screen in P7's passive live observation (tmp/p7/live/observe_20261125_220446.jsonl,
# no input sent): 341 readings without a line, 105 with 1-2 noise lines such as this one (UNKNOWN_SCREEN).
FADED_NOISE = [L("匕 0 ／", 1628, 445, 180, 70)]
# The cab view while still PAUSED at the end of the 驾驶 transition: P12 read 19 lines there (UNKNOWN_SCREEN;
# the texts are not logged). The texts are a recorded HUD reading of the old run log (data/run.log 15:14:57,
# deliver: "no dialogue yet ... (screen: ...)"); text only, no geometry.
CAB_HUD = ["亠巛", "C28 ， 196", "日 3%", "废金属", "21 吨", "伯尔尼 〔 CH 〕 RT Log", "@ + 2 时 28 分", "周五 0 ： 25",
           "km/h", "15", "20", "km/h", "25", "30", "/ 7 天 ： € 9 ， 596", "0 ％", "€1 ， 415", "回 11 时", "F5 Q",
           "周五 0 ： 25 ； 0 分 ； 0 km"]

# ------------------------------------------------------------------ SCRIPTED (no recording)
HEALTH = [L("健康提醒", 1200, 400, 160, 30), L("请适度游戏", 1150, 700, 260, 24)]
MAIN_MENU = [L("继续生涯", 200, 600, 140, 30), L("切换生涯", 200, 700, 140, 30), L("退出", 200, 900, 60, 30)]
MAIN_MENU_CONTINUE = (200, 600, 340, 630)
SETTINGS = [L("游戏设置", 200, 100, 140, 30), L("按键和按钮", 200, 300, 160, 30)]
SYSTEM_POPUP = [L("退出游戏", 1900, 950, 140, 30), L("维修保养", 1466, 1368, 78, 20), L("内容目录", 1616, 1368, 78, 20)]
SYSTEM_EXIT_RECT = (1900, 950, 2040, 980)
JOB_LIST = [
    L("快速任务", 200, 80, 140, 30),
    L("巴黎 (F) > 伯尔尼 (CH)", 300, 250, 300, 24),        # a known-bad destination (data/bad_destinations.json)
    L("兰斯 (F) > 布鲁尔 (B)", 300, 400, 300, 24),
    L("加来 (F) > 里尔 (F)", 300, 550, 300, 24),
    L("接受任务", 2100, 1300, 160, 40),
]
CARD_BERN = (300, 250, 600, 274)
CARD_BRUEL = (300, 400, 600, 424)
CARD_LILLE = (300, 550, 600, 574)
ACCEPT_RECT = (2100, 1300, 2260, 1340)
JOB_LIST_EMPTY = [L("快速任务", 200, 80, 140, 30), L("接受任务", 2100, 1300, 160, 40)]
CANCEL_CONFIRM = [L("确认", 1254, 484, 50, 24), L("你真的要取消当前任务吗 ？", 1150, 740, 260, 20),
                  L("是", 1150, 912, 20, 24), L("否", 1390, 912, 20, 24)]
CANCEL_YES_RECT = (1150, 912, 1170, 936)
CANCEL_CONFIRM_NO_YES = [ln for ln in CANCEL_CONFIRM if ln.text != "是"]
HUD_DELIVER = [L("按如下按键处理运输任务：Enter", 2100, 1000, 300, 20)]
HUD_TOO_FAR = [L("距离太远，无法跳过泊车", 2100, 1000, 300, 20)]
HUD_REFUEL = [L("按 Enter 为油箱加油", 2100, 1000, 300, 20)]
HUD_ENGINE_OFF = [L("使用以下按钮关闭发动机：E", 2100, 1000, 300, 20)]
DELIVERY_DIALOG = [L("挂车运输", 1220, 300, 120, 30), L("稳妥：我该把它放哪？", 1100, 600, 360, 24),
                   L("抱歉，我现在很急（跳过）", 1100, 700, 360, 24), L("确认", 1254, 1000, 50, 24)]
DELIVERY_DIALOG_PICKED = [ln for ln in DELIVERY_DIALOG if ln.text != "确认"]     # 确认 unreadable once highlighted
SKIP_RECT = (1100, 700, 1460, 724)
DELIVERY_CONFIRM_RECT = (1254, 1000, 1304, 1024)
RESULTS_PAGE2 = [L("任务完成", 1230, 82, 104, 24), L("总收入", 1200, 600, 100, 24), L("继续", 1250, 1300, 60, 30)]
RESULTS_CONTINUE_RECT = (1250, 1300, 1310, 1330)
UNKNOWN = [L("ⅩⅩ", 400, 400, 40, 20)]
