"""玩家策略的共用判断。判断本身由插件按计划算好放在 manage.state 里（唯一来源），这里只负责读取。

- should_overtime(state)：能源满后是否继续工作（plan.md 3.3）。插件的 `overtime` 字段只在能源达标、非核心日出现：
  allowed=True 表示加班上限未到且没有阻断原因；blockers 列出不能加班的原因（到达上限、出逃、考验单位、主力残血、
  任务已完成、下一档考验护甲不够）。
"""
from __future__ import annotations


def should_overtime(state: dict) -> bool:
    """计划给了加班上限且插件判定可以加班时为真。计划不设上限（cap=None，如第 1–5 天）时自动脚本不加班，交给玩家判断。"""
    ot = state.get("overtime")
    return bool(ot and ot.get("allowed") and ot.get("cap") is not None)


def overtime_blockers(state: dict) -> list[str]:
    ot = state.get("overtime") or {}
    return list(ot.get("blockers") or [])
