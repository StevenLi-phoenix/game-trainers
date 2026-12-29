"""把桥返回的 JSON 排成紧凑文本：列表一行一条，省略空字段。"""
from __future__ import annotations

import json


def money(v) -> str:
    if v is None:
        return "?"
    a = abs(v)
    s = f"{a / 1e6:.2f}M" if a >= 1e6 else f"{a / 1e3:.0f}k" if a >= 1e4 else f"{a:.0f}"
    return ("-" if v < 0 else "") + s


def cell(v) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return str(v)


def row(d: dict, skip: tuple[str, ...] = ()) -> str:
    return " ".join(f"{k}={cell(v)}" for k, v in d.items() if v not in (None, "", [], {}) and k not in skip)


def state(s: dict) -> str:
    if s.get("where") != "game":
        return f"[{s.get('where')}] 不在对局中"
    f = s["finance"]
    y = f["last12m"]
    names = (("income", "收入"), ("running", "运营"), ("construction", "建设"), ("vehicles", "购车"), ("interest", "利息"), ("loans", "借还贷"), ("net", "净"))
    parts = " ".join(f"{n} {money(y[k])}" for k, n in names if y.get(k) is not None)
    out = [f"{s['date']} 速度{s['speed']} | 现金 {money(s['balance'])} 贷款 {money(s.get('loan'))} | {'今年' if f.get('calendar') else '近12个月'} {parts}"]
    if p := f.get("prev12m"):
        out.append(("去年 " if f.get("calendar") else "再前12个月 ") + " ".join(f"{n} {money(p[k])}" for k, n in names if k in ("income", "net") and p.get(k) is not None))
    if c := s.get("company"):
        out.append("公司 " + row(c))
    if li := s.get("lines"):
        out.append(f"线路 {li['lines']} 车辆 {li['vehicles']}")
        for p in li.get("problems") or []:
            out.append("  问题 " + row(p))
    return "\n".join(out)


def render(cmd: str, r) -> str:
    if cmd == "state" and isinstance(r, dict):
        return state(r)
    if isinstance(r, list):
        return "\n".join(row(x) if isinstance(x, dict) else cell(x) for x in r) or "（空）"
    if isinstance(r, dict):
        out = []
        for k, v in r.items():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                out.append(f"{k}:")
                out += ["  " + row(x) for x in v]
            elif v not in (None, "", [], {}):
                out.append(f"{k}: {cell(v)}")
        return "\n".join(out)
    return cell(r)
