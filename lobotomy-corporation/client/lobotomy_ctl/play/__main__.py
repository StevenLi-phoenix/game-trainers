"""python -m lobotomy_ctl.play <command> —— 一条命令走完一天的标准流程（plan.md 第 3 节）。用法见 docs/game-api.md「玩家命令 play」。"""
from __future__ import annotations

import argparse
import sys
import time

from .. import schedule
from ..client import Client, GameError
from ..clock import show_mode
from . import handoff, kether, prepare, story
from .common import Ctx, load_overrides
from .workday import Workday

from .prepare import RESTART_BUDGET


def _picks(s: str | None) -> list:
    return [int(x) for x in s.split(",")] if s else []


def _restarts(ctx: Ctx) -> int:
    try:
        return int((ctx.c.call("plan.status") or {}).get("restartsToday") or 0)
    except GameError:
        return 0


def attempt_no(restarts_today: int) -> int:
    """今天第几次尝试 = 插件记的今天已重开次数 + 1。不用本进程的计数：中途按 PID 停掉 play、手动 day.restart 后再跑
    （第 28 天），本进程从 1 数起，交接里写成"尝试 1 次"，实际是第 2 次。"""
    return int(restarts_today or 0) + 1


def fails_path(day) -> str:
    import os
    from .common import LOG_DIR
    return os.path.join(LOG_DIR, f"run{schedule.run_label()}-day{day}-fails.json")


def load_fails(path: str, restarts_today: int) -> list[str]:
    """今天已经记下的失败原因（跨进程：第 33 天主控按 PID 停掉 play 再重跑，进程内的列表丢了，
    "连续两次非琥珀失败就停"永远数不到 2）。今天还没重开过就从空开始。"""
    import json
    if not restarts_today:
        return []
    try:
        with open(path, encoding="utf-8") as f:
            return list(json.load(f))[-restarts_today:]
    except (OSError, ValueError):
        return []


def save_fails(path: str, fails: list[str]) -> None:
    import json
    with open(path, "w", encoding="utf-8") as f:
        json.dump(fails, f, ensure_ascii=False)


def hold_restarts(reasons: list[str], mission) -> bool:
    """104 黄昏日：连续两次不是因为琥珀黄昏失败（出逃连锁、死人）就不再重开，停下交给主控，别把重开次数耗光
    （第 32 天三次都输在连锁出逃上，没走到黄昏）。reasons 是本进程里今天各次失败的原因。"""
    if mission != 104 or len(reasons) < 2:
        return False
    return not any("琥珀" in r for r in reasons[-2:])


def run_workday(ctx: Ctx, make) -> dict:
    """第 48、49 天游戏停不下来：指挥的代码出错就记下来、重新接手（最多 8 次），不能让工作日没人管。"""
    for n in range(8):
        try:
            return make().run()
        except Exception as e:  # noqa: BLE001
            if not (kether.hands_off(ctx.day) or show_mode()) or not str(ctx.phase()).startswith("manage"):
                raise
            import traceback
            ctx.note(f"指挥代码出错，重新接手（{n + 1}）：{e!r}")
            ctx.log(traceback.format_exc())
    return dict(status="failed", reason="指挥代码连续出错", deaths=[], meltdownLevel=None)


def leave_workday(ctx: Ctx) -> None:
    """离开停不下来的工作日：有额度重开到部署阶段，没有就回标题（存档还在今天早上）。"""
    if not str(ctx.phase()).startswith("manage"):
        return
    if not show_mode() and _restarts(ctx) < RESTART_BUDGET and ctx.try_call("day.restart") is not None:
        ctx.wait_phase(lambda p: p.startswith("prepare"), what="prepare after restart")
        ctx.note("已 day.restart，停在部署阶段")
    else:
        ctx.call("game.title")
        ctx.note("已回标题，存档还在今天早上")


def run_day(ctx: Ctx, a) -> int:
    """从当前阶段走到下一天的部署阶段（或 --stop-before-extract 时停在抽取）。返回码：0 完成，2 失败预算用完，3 需要模型处理。"""
    st_info = None
    work = None
    result = None
    attempts = 0
    picks = _picks(a.pick)
    ph = ctx.phase()
    day = ctx.c.call("state").get("day")
    ctx.day = day
    fpath = fails_path(day)
    fails: list[str] = load_fails(fpath, _restarts(ctx))
    if ph.startswith(("story", "loading", "scene")):
        info = story.run_story(ctx, picks, a.expand, a.force_reason, a.stop_before_extract)
        picks = []
        if info["phase"].startswith("story"):
            return 3
        ph = info["phase"]
    if ph.startswith("prepare"):
        prepare.deploy(ctx)
        if a.prep_only:
            return 0
        if not prepare.start(ctx):
            return 3
        ph = ctx.phase()
    while ph.startswith("manage"):
        attempts = attempt_no(_restarts(ctx))
        ctx.attempt = attempts
        ctx.say(f"[工作日] 第 {day} 天，第 {attempts} 次尝试（今天已重开 {_restarts(ctx)} 次）")
        work = run_workday(ctx, lambda: Workday(ctx, overtime=a.overtime, step=a.step, max_seconds=a.max_seconds, ot_level=a.ot_level))
        ctx.say(f"  -> {work['status']}：{work['reason']}；能源 {work.get('energy') or 0:.0f}/{work.get('energyNeed')}"
                f"；最高熔毁 L{work['meltdownLevel']}；死亡 {len(work['deaths'])}" + (f"（{'；'.join(work['deaths'])}）" if work["deaths"] else ""))
        ctx.trace("workday_end", status=work["status"], reason=work["reason"], deaths=work["deaths"], escapes=work.get("escapes"),
                  energy=work.get("energy"), energyNeed=work.get("energyNeed"), meltdownLevel=work.get("meltdownLevel"))
        if work["status"] == "ended":
            break
        if show_mode() or kether.hands_off(day) and (a.one_try or work["status"] == "stuck"):     # 不能暂停：留在工作日里没人指挥会死光（坏结局），马上离开
            ctx.note(f"第 {attempts} 次停下：{work['reason']}")
            leave_workday(ctx)
            _write_handoff(ctx, day, work, attempts, None, None)
            return 2
        if work["status"] == "stuck":
            ctx.note(f"工作日卡住（{work['reason']}），已暂停，交给模型")
            _write_handoff(ctx, day, work, attempts, None, None)
            return 3
        ctx.note(f"第 {attempts} 次失败：{work['reason']}")
        fails.append(str(work["reason"]))
        save_fails(fpath, fails)
        if a.one_try:
            ctx.try_call("time.pause")
            ctx.note("--one-try：失败后停在工作日（已暂停），不重开；重开用 day.restart，照样占额度")
            return 2
        pd = schedule.day(day)
        if hold_restarts(fails, pd.mission if pd else None):
            ctx.note("连续两次不是因为琥珀黄昏失败：不再重开，停在工作日（已暂停）交给主控")
            _write_handoff(ctx, day, work, attempts, None, None)
            return 3
        if _restarts(ctx) >= RESTART_BUDGET:
            _write_handoff(ctx, day, work, attempts, None, None)
            return 2
        ctx.trace("restart", reason=str(work["reason"]), restartsToday=_restarts(ctx), fails=fails)
        r = ctx.try_call("day.restart")
        if r is None:
            _write_handoff(ctx, day, work, attempts, None, None)
            return 2
        ctx.wait_phase(lambda p: p.startswith("prepare"), what="prepare after restart")
        if (r or {}).get("restartsToday", 0) >= RESTART_BUDGET:
            if not (pd and pd.cores):
                ctx.note(f"同一天失败 {RESTART_BUDGET} 次，停在部署阶段交给主控（plan.md 3.3）")
                _write_handoff(ctx, day, work, attempts, None, None)
                return 2
            ctx.note(f"核心日重开 {RESTART_BUDGET} 次用完：最后一次不开核心、按普通日打完（prepare.core_fallback）")
        prepare.deploy(ctx)
        if not prepare.start(ctx):
            return 3
        ph = ctx.phase()
    if work and day == 50:      # 真结局：没有结算画面
        ctx.say(f"[结局] 片尾结束，phase={kether.credits(ctx)}")
        ctx.say(f"[交接] 已追加 {_write_handoff(ctx, day, work, max(attempts, 1), None, None)}")
        return 0
    if work:  # 工作日结束 -> 结算界面
        ctx.wait_phase(lambda p: p == "result" or p.startswith(("story", "loading")), timeout=120, what="result")
    if ctx.phase() == "result":
        result = (ctx.c.call("state").get("result") or {})
        ctx.say(f"[结算] 能源 {result.get('energy', 0):.0f}/{result.get('energyNeed')}；存活 {result.get('agentsAlive')}/{result.get('agentsTotal')}"
                + "".join(f"；任务 {m['id']} {m.get('current')}/{m.get('goal')}" for m in result.get("missions") or []))
        gone = (result.get("agentsTotal") or 0) - (result.get("agentsAlive") or 0)
        if work is not None and gone > len(work.get("deaths") or []):     # 以游戏的结算为准（第 22 天漏记 1 人）
            work["deaths"] = list(work.get("deaths") or []) + [f"结算少了 {gone} 人，工作日只记到 {len(work.get('deaths') or [])} 人"]
            ctx.note(work["deaths"][-1])
        if a.stop_at_result:
            ctx.say("[停止] --stop-at-result：停在结算窗口")
            return 0
        if kether.stop_at_result(day):
            ctx.say(f"[停止] 计划到第 {day} 天为止，停在结算窗口（再往下走第 49 天早上就是坏结局）")
            ctx.say(f"[交接] 已追加 {_write_handoff(ctx, day, work, max(attempts, 1), result, None)}")
            return 0
        ctx.call("result.next")
        time.sleep(3)
        ctx.day = day + 1
        st_info = story.run_story(ctx, picks, a.expand, a.force_reason, a.stop_before_extract)
    path = _write_handoff(ctx, day, work, max(attempts, 1), result, st_info)
    ctx.say(f"[交接] 已追加 {path}")
    ph = ctx.phase()
    ctx.say(f"[停止] phase={ph}")
    return 3 if ph.startswith("story") else 0


def _write_handoff(ctx, day, work, attempts, result, st_info) -> str:
    e = handoff.collect(ctx, day, work, attempts, result, st_info)
    return handoff.append(handoff.format_entry(e))


def status(ctx: Ctx) -> int:
    """当前阶段的决策摘要（只读）。"""
    st = ctx.c.call("state")
    ph = st.get("phase")
    ctx.say(f"phase={ph} day={st.get('day')} lob={st.get('lob')}")
    if ph == "story.extract":
        story._preview(ctx, st)
    elif str(ph).startswith("prepare"):
        p = st.get("prepare") or {}
        ctx.say(f"todayPlan={p.get('todayPlan')}")
        prepare._summary(ctx, ctx.c.call("state", detail="full"), ctx.c.call("equip.list"), 0)
    elif str(ph).startswith("manage"):
        s = ctx.c.call("manage.state")
        ctx.say(f"E={s.get('energy', 0):.0f}/{s.get('energyNeed')} L{s.get('meltdownLevel')} hostiles={[(h.get('name'), int(h.get('hp') or 0)) for h in s.get('hostiles') or []]}"
                f" overtime={s.get('overtime')} warnings={s.get('warnings')}")
    elif ph == "result":
        ctx.say(str(st.get("result", {}).get("missions")))
    p = schedule.day((st.get("day") or 0) + (1 if ph == "result" else 0))
    if p:
        ctx.say(f"计划：{p.task or '-'}；扩建 {p.expand[:1]}；核心 {p.cores}；任务 {p.mission}；加班上限 {p.overtime_cap}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m lobotomy_ctl.play", description=__doc__)
    ap.add_argument("command", choices=["day", "story", "prep", "status"])
    ap.add_argument("--pick", help="抽取：候选 index 或 metaId（第 21–24 天两次抽取用逗号分隔）；不给则按打分")
    ap.add_argument("--force-reason", help="所选候选需要 force 时的理由（插件记日志）")
    ap.add_argument("--expand", help="扩建部门（默认按计划 story.planExpand）")
    ap.add_argument("--stop-before-extract", action="store_true", help="到抽取阶段先停下，打印候选打分，等模型 --pick")
    ap.add_argument("--overtime", choices=["plan", "no", "yes"], default="plan",
                    help="plan=按 policy.should_overtime（默认）；no=能源满就收工；yes=插件允许就加班（计划不设上限的日子也加）")
    ap.add_argument("--ot-level", type=int, default=None,
                    help="和 --overtime yes 一起用：熔毁等级到这个数字就收工（计划不设上限的日子用，比如第 4–5 天没有考验时练级）")
    ap.add_argument("--override", help="覆盖文件（JSON：prepare / work 段，见 play/prepare.py、play/workday.py 文档）")
    ap.add_argument("--work-override", help="只覆盖派工规则的 JSON 文件（等同 --override 的 work 段）")
    ap.add_argument("--step", type=float, default=1.0, help="有敌对单位时每步推进的游戏秒数")
    ap.add_argument("--stop-at-result", action="store_true", help="打完当天停在结算窗口，不进下一天（练习同一天用，tools/practice_day.py）")
    ap.add_argument("--one-try", action="store_true", help="失败后不自动重开：暂停、返回 2，先复盘改打法再 day.restart")
    ap.add_argument("--max-seconds", type=float, default=2700, help="单次工作日的墙钟上限")
    ap.add_argument("-v", "--verbose", action="store_true", help="把详细日志也打到 stdout（默认只写 logs/play/）")
    return ap


def main(argv: list[str] | None = None, client: Client | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    a = build_parser().parse_args(argv)
    ov = load_overrides(a.override)
    if a.work_override:
        ov.setdefault("work", {}).update(load_overrides(a.work_override))
    a.prep_only = a.command == "prep"
    ctx = Ctx(client, ov, a.verbose)
    try:
        if a.command == "status":
            return status(ctx)
        if a.command == "story":
            info = story.run_story(ctx, _picks(a.pick), a.expand, a.force_reason, a.stop_before_extract)
            return 3 if info["phase"].startswith("story") else 0
        return run_day(ctx, a)
    finally:
        try:
            ctx.c.call("time.nopause", on=False)
        except GameError:
            pass


if __name__ == "__main__":
    sys.exit(main())
