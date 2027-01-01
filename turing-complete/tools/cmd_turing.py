"""《图灵完备》专用的命令，由 llm-desk/tools/game.py 载入。"""
import desk

COMMANDS = ("verilog", "program", "isa")
INLINE = ("program", "isa")  # verilog 要跑综合，另起进程


def run(cmd, rest, do, grab, flash, pointer):
    h = desk.window("turing")
    if cmd == "verilog":
        import ingame
        if rest[:1] in (["ports"], ["score"]):
            flash()
        return ingame.run(h, rest) + "\n" + do(["shot"])
    import program
    if not rest:  # 不带内容就是读
        flash()
    try:
        return program.run(h, cmd, rest)
    except SystemExit as e:
        raise ValueError(str(e))
