"""Run summary from a structured event log (docs/architecture.md §2.6.5).

    .venv/Scripts/python.exe scripts/eventlog_report.py [RUN.jsonl] [--json]

Without a path, the newest ``data/events/run_*.jsonl``. Sections:

* run: records, clock span, wall span, game-time span;
* states: visits, time in state, outcomes (verified / failed / timeout / predicate) per state;
* transitions: (from, on, to) counts with their reasons;
* skill outcomes: verified and failed counts per skill, with failure reasons;
* fines, errors (grouped by reason), open facts, knowledge writes;
* timing: per key, samples and maximum (E10 data);
* the last state and whether the machine ended.

The report reads the log only; it writes nothing. No numeric constants.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ets2bot.eventlog import EVENTS_DIR, read_jsonl  # noqa: E402


def summarise(records: list[dict]) -> dict:
    kinds = Counter(r.get("kind") for r in records)
    tc = [r["t_clock"] for r in records if isinstance(r.get("t_clock"), (int, float))]
    tw = [r["t_wall"] for r in records if isinstance(r.get("t_wall"), (int, float))]
    gt = [r["game_time"] for r in records if isinstance(r.get("game_time"), (int, float))]
    visits: dict[str, dict] = defaultdict(lambda: {"visits": 0, "time_s": 0, "outcomes": Counter()})
    trans: Counter = Counter()
    whys: dict[tuple, Counter] = defaultdict(Counter)
    skills: dict[str, dict] = defaultdict(lambda: {"verified": 0, "failed": 0, "why_failed": Counter()})
    fines, errors, open_facts, knowledge = [], Counter(), Counter(), []
    timing: dict[str, list[float]] = defaultdict(list)
    last_state, ended = None, False
    for r in records:
        k, d, st = r.get("kind"), r.get("data") or {}, r.get("state")
        if k == "skill_start":
            visits[st]["visits"] += 1
            last_state = st
        elif k == "transition":
            src, dst, on = d.get("from"), d.get("to"), d.get("on")
            trans[(src, on, dst)] += 1
            whys[(src, on, dst)][d.get("why")] += 1
            if src != "SELECT" and src in visits:
                visits[src]["outcomes"][on] += 1
                if isinstance(d.get("dt_state"), (int, float)):
                    visits[src]["time_s"] += d["dt_state"]
            if dst == "END":
                ended = True
                last_state = "END"
        elif k == "skill_verified":
            skills[str(d.get("skill"))]["verified"] += 1
        elif k == "skill_failed":
            s = skills[str(d.get("skill"))]
            s["failed"] += 1
            s["why_failed"][str(d.get("why"))] += 1
        elif k == "fine":
            fines.append({"t_clock": r.get("t_clock"), "state": st, "event": d.get("event"), "attrs": d.get("attrs")})
        elif k == "error":
            errors[str(d.get("why"))] += 1
        elif k == "open_fact":
            open_facts[f"{d.get('quantity')}: {d.get('why')}"] += 1
        elif k == "knowledge":
            knowledge.append({"state": st, "kind": d.get("kind"), "key": d.get("key"),
                              "written": d.get("written"), "why": d.get("why"), "transition": d.get("transition")})
        elif k == "timing" and isinstance(d.get("dt"), (int, float)):
            timing[str(d.get("key"))].append(float(d["dt"]))
    return {
        "records": len(records), "kinds": dict(kinds),
        "clock_span_s": (max(tc) - min(tc)) if tc else None,
        "wall_span_s": (max(tw) - min(tw)) if tw else None,
        "game_span_min": (max(gt) - min(gt)) if gt else None,
        "states": {s: {"visits": v["visits"], "time_s": v["time_s"], "outcomes": dict(v["outcomes"])}
                   for s, v in sorted(visits.items())},
        "transitions": [{"from": a, "on": o, "to": b, "n": n, "why": dict(whys[(a, o, b)])}
                        for (a, o, b), n in trans.most_common()],
        "skills": {s: {"verified": v["verified"], "failed": v["failed"], "why_failed": dict(v["why_failed"])}
                   for s, v in sorted(skills.items())},
        "fines": fines, "errors": dict(errors.most_common()), "open_facts": dict(open_facts),
        "knowledge": knowledge,
        "timing": {k: {"n": len(v), "max_s": max(v), "samples_s": v} for k, v in sorted(timing.items())},
        "last_state": last_state, "ended": ended,
    }


def render(path: str, s: dict) -> str:
    def fmt(v):
        return "-" if v is None else (f"{v:.1f}" if isinstance(v, float) else str(v))
    out = [f"# Run {os.path.basename(path)}", "",
           f"records {s['records']}; clock span {fmt(s['clock_span_s'])} s; wall span {fmt(s['wall_span_s'])} s; "
           f"game span {fmt(s['game_span_min'])} min; last state {s['last_state']}"
           + (" (ended)" if s["ended"] else ""), "",
           "## Record kinds", ""]
    out += [f"- {k}: {n}" for k, n in sorted(s["kinds"].items())]
    out += ["", "## States", "", "| state | visits | time s | outcomes |", "|---|---|---|---|"]
    for st, v in s["states"].items():
        oc = ", ".join(f"{k} {n}" for k, n in sorted(v["outcomes"].items()))
        out.append(f"| {st} | {v['visits']} | {v['time_s']:.1f} | {oc} |")
    out += ["", "## Transitions", "", "| from | on | to | n | why |", "|---|---|---|---|---|"]
    for t in s["transitions"]:
        why = "; ".join(f"{w} ({n})" for w, n in t["why"].items())
        out.append(f"| {t['from']} | {t['on']} | {t['to']} | {t['n']} | {why} |")
    out += ["", "## Skill outcomes", ""]
    for sk, v in s["skills"].items():
        out.append(f"- {sk}: verified {v['verified']}, failed {v['failed']}")
        out += [f"  - {w} ({n})" for w, n in v["why_failed"].items()]
    out += ["", f"## Fines ({len(s['fines'])})", ""]
    out += [f"- t {fmt(f['t_clock'])} in {f['state']}: {f['event']} {json.dumps(f['attrs'], ensure_ascii=False)}"
            for f in s["fines"]] or ["- none"]
    out += ["", "## Errors", ""] + ([f"- {w} ({n})" for w, n in s["errors"].items()] or ["- none"])
    out += ["", "## Open facts", ""] + ([f"- {w} ({n})" for w, n in s["open_facts"].items()] or ["- none"])
    out += ["", "## Knowledge", ""]
    out += [f"- {k['kind']} {k['key'] or ''}: {'written' if k['written'] else 'not written'}"
            + (f" ({k['why']})" if k.get("why") else "") + f" [{k['transition']}]" for k in s["knowledge"]] or ["- none"]
    out += ["", "## Timing (E10)", "", "| key | n | max s |", "|---|---|---|"]
    out += [f"| {k} | {v['n']} | {v['max_s']:.3f} |" for k, v in s["timing"].items()]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", help="event log (default: newest data/events/run_*.jsonl)")
    ap.add_argument("--json", action="store_true", help="machine-readable summary")
    a = ap.parse_args(argv)
    path = a.path
    if path is None:
        runs = sorted(glob.glob(os.path.join(EVENTS_DIR, "run_*.jsonl")))
        if not runs:
            print(f"no event logs in {EVENTS_DIR}", file=sys.stderr)
            return 1
        path = runs[-1]
    s = summarise(list(read_jsonl(path)))
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=1, default=str))
    else:
        sys.stdout.write(render(path, s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
