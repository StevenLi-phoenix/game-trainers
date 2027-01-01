"""苏丹的游戏专用的命令。game.py 每次调用都重新载入本文件，改完马上生效；COMMANDS 里加了新名字，要重启一次驱动，PTC 里才有这个函数。"""
COMMANDS = ('hand', 'read_on', 'put_card', 'look', 'tap')


def run(cmd, rest, do, grab, flash, pointer):
    """do(["click", "x", "y"]) 执行通用操作，grab() 截一张 1280x720 的图，flash() 闪绿框（直接读界面内容时用），pointer() 是虚拟鼠标的状态。"""
    if cmd in COMMANDS:  # 直接读游戏、直接派发点击，见 sultan_ui.py
        import importlib, il2cpp, sultan_ui
        importlib.reload(il2cpp)
        importlib.reload(sultan_ui)
        flash()
        with il2cpp.lock(sultan_ui.pid()):  # 整条命令期间独占，别的进程插进来会放掉这里拿着的对象
            return getattr(sultan_ui, cmd)(rest)
