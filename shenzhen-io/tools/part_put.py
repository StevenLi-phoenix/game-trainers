"""深圳 I/O：用展开视图的坐标放零件。零件栏只有普通视图里有，板子大时放不到的地方要先挪视野，这里一并做掉。"""
import time

import board_read as B
from board_wide import offset, small


def run(grab, do, px, py, x, y):
    def flip():
        do("click", 95, 27)
        do("hover", 640, 700)
        time.sleep(.6)
        return grab()
    now = grab()
    if small(now):
        full = flip()
        now = flip()
    else:
        full = now
        now = flip()
    if small(full) or not small(now):
        return "没能在两种视图之间切换，截图看看有没有弹窗挡着"
    for _ in range(4):
        d = offset(full, now)
        if d is None:
            return "普通视图里东西太少，对不上位置：先用中键把视野移到有零件或圆环的地方再试"
        tx, ty = x - d[0], y - d[1]
        if 190 < tx < 990 and 100 < ty < 320:
            break
        mx, my = max(-420, min(420, 590 - tx)), max(-170, min(170, 210 - ty))  # 按住中键把视野拖过去
        ax, ay = 590 - mx // 2, 210 - my // 2
        do("mouse", "move", ax, ay)
        do("mouse", "down", "middle")
        time.sleep(.1)
        do("mouse", "move", ax + mx, ay + my, .4)
        time.sleep(.1)
        do("mouse", "up", "middle")
        do("hover", 640, 700)
        time.sleep(.4)
        now = grab()
    else:
        return "视野挪了几次还是到不了那里，这个位置可能在板子外面"
    do("drag", px, py, tx, ty)
    time.sleep(.3)
    flip()
    return "放了，下面是展开视图里的板子（点左上角 F 可以收回去）：\n" + B.read(grab())
