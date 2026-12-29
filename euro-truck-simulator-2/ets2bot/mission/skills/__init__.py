"""Mission skills (docs/architecture.md §2.6.3 skill column, §3.8 `Skill`; packages P9a / P9b).

* ``ui_skills`` (P9a): boot, menus, unknown, take_job, sleep, deliver, results, tow, cancel_job, refuel.
* ``drive_skills`` (P9b): the driving skills; merged in when that module exists.

``make_all(estimator=None)`` returns every skill keyed by the name the mission table uses
(``table.STATES[*].skill``, ``table.SKILL_ALIASES``), for ``MissionMachine(ctx, skills=...)``.
``ALL`` is ``make_all()`` built on first access (no estimator: the skills use ``ctx.estimator``).
"""
from __future__ import annotations

import importlib
import inspect

from .ui_skills import UI_SKILL_NAMES, make_ui_skills

__all__ = ["make_ui_skills", "make_all", "UI_SKILL_NAMES", "ALL"]

_DRIVE_MODULE = __name__ + ".drive_skills"
_DRIVE_NAMES = ("SKILLS", "ALL", "DRIVE_SKILLS")
_DRIVE_FACTORIES = ("make_drive_skills", "make_skills")


def _drive_skills(estimator=None) -> dict:
    """P9b's skills: a factory (``make_drive_skills`` / ``make_skills``) or a dict (``SKILLS`` / ``ALL``
    / ``DRIVE_SKILLS``) of ``drive_skills``; {} while that module does not exist."""
    try:
        mod = importlib.import_module(_DRIVE_MODULE)
    except ModuleNotFoundError as e:
        if e.name == _DRIVE_MODULE:
            return {}
        raise                                   # a missing dependency of drive_skills is a real error
    for f in _DRIVE_FACTORIES:
        fn = getattr(mod, f, None)
        if callable(fn):
            try:
                takes_arg = bool(inspect.signature(fn).parameters)
            except (TypeError, ValueError):
                takes_arg = False
            return dict(fn(estimator) if takes_arg else fn())
    for n in _DRIVE_NAMES:
        d = getattr(mod, n, None)
        if isinstance(d, dict):
            return dict(d)
    return {}


def make_all(estimator=None) -> dict:
    """Every skill by table name. A name both packages register is P9b's only if P9a has none."""
    out = _drive_skills(estimator)
    out.update(make_ui_skills(estimator))
    return out


def __getattr__(name: str):
    if name == "ALL":
        value = make_all()
        globals()["ALL"] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
