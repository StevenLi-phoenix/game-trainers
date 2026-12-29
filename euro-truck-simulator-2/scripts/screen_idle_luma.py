"""Measure b_luma, the noise bound of the §2.6.3 brightness facet (rd15, observe.load_luma_bound), per
screen kind (DESKTOP; unclassified = no signature: PAUSE_EMPTY / UNKNOWN_SCREEN) from consecutive reads of
the game, read-only: no input is ever sent; every grab is refused unless the game is in the foreground.

    python scripts/screen_idle_luma.py record --n 150 --out tmp/p7/idle_rec
        Grab and OCR the game window N times, one read after another (the estimator's cadence: a read
        starts when the previous one ends). Per read: perf_counter time, telemetry frame and pause flag,
        screen value, matched signature, observe.capture_luma of the capture and of the capture faded by
        5 % (round(0.95 * capture)), and a 1/8-size thumbnail OUT/rNNN.png. Writes OUT/reads.json and
        OUT/sheet_K.png (contact sheets with the read numbers) for labelling.

    python scripts/screen_idle_luma.py fold --set tmp/p7/idle_rec=0-6,14-47 --set DIR2=...
        The labels: per recording, ranges of read numbers that lie inside one camera shot of one screen
        state, seen on the contact sheets (no fade, no cut, no input). Labelling rule used: the reads
        visibly faded on the sheet, and one read on each side of them (a fade's first and last steps are
        too small to see at 1/8 size), are left out. The noise sample of a kind is |delta capture_luma|
        of consecutive reads inside one range whose two reads are both of that kind (same state).
        Writes data/ident/screen_idle.json, per kind under "kinds":
          b_luma   the sample maximum; with n >= 59 it covers 95 % of the noise with 95 % confidence
                   (order statistics, §2.7), so observe uses it only then;
          check    the smallest change a real transition makes, the recorded 5 % fade step: the minimum
                   over the kind's in-shot reads of capture_luma(capture) - capture_luma(round(0.95 *
                   capture)); margin = fade step - b_luma; ok = b_luma < fade step (else observe withdraws
                   the facet for the kind);
          the sample, its source and the labels, so it can be re-measured and re-folded.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

WILKS_N = 59          # §2.7: the max of n >= 59 samples bounds 95 % of the population with 95 % confidence


def record(n: int, out: str) -> None:
    from PIL import Image, ImageDraw
    from ets2bot import screen as scr
    from ets2bot import shm
    from ets2bot import winput as w
    from ets2bot.contracts import OcrLine
    from ets2bot.mission import observe as O
    from ets2bot.mission import screens as S

    os.makedirs(out, exist_ok=True)
    br = shm.Bridge()
    rows = []
    for i in range(n):
        if not w.game_focused():
            print(f"read {i}: the game is not in the foreground: stop")
            break
        t = br.read()
        frame, paused = int(t.frame), int(t.paused)
        t0 = time.perf_counter()
        img = scr.grab()
        if not w.game_focused():
            print(f"read {i}: the focus changed during the grab: stop")
            break
        lines = [OcrLine(ln.text, int(ln.x), int(ln.y), int(ln.w), int(ln.h)) for ln in scr.ocr(img)]
        v, m = S.classify_matched(lines, "PAUSED" if paused else "LIVE")
        luma = O.capture_luma(img)
        faded = O.capture_luma(np.round(img * 0.95).astype(np.uint8))
        rows.append({"i": i, "t": t0, "frame": frame, "paused": paused, "screen": v, "sig": v if m else None,
                     "n_lines": len(lines), "luma": luma, "luma_fade5": faded})
        Image.fromarray(img[::8, ::8]).save(os.path.join(out, f"r{i:03d}.png"))
    meta = {"what": "consecutive reads of the game window, no input sent (scripts/screen_idle_luma.py record)",
            "recorded": time.strftime("%Y-%m-%d %H:%M:%S"), "reads": rows}
    with open(os.path.join(out, "reads.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    per, cols = 60, 10
    for k in range(0, len(rows), per):
        chunk = rows[k:k + per]
        th = [Image.open(os.path.join(out, f"r{r['i']:03d}.png")) for r in chunk]
        tw, thh = th[0].size
        sheet = Image.new("RGB", (cols * tw, ((len(th) + cols - 1) // cols) * thh), "black")
        d = ImageDraw.Draw(sheet)
        for j, (r, im) in enumerate(zip(chunk, th)):
            x, y = (j % cols) * tw, (j // cols) * thh
            sheet.paste(im, (x, y))
            d.text((x + 3, y + 2), f"{r['i']} {r['luma']:.1f}", fill=(255, 255, 0))
        sheet.save(os.path.join(out, f"sheet_{k // per}.png"))
    d = [abs(b["luma"] - a["luma"]) for a, b in zip(rows, rows[1:])]
    print(f"{len(rows)} reads -> {out}; |delta luma| per pair: {[round(x, 3) for x in d]}")


KINDS = ("DESKTOP", "unclassified")


def kind_of(read: dict) -> str | None:
    """observe.LUMA_KINDS of a recorded read: its matched signature DESKTOP, or none (unclassified)."""
    return "DESKTOP" if read.get("sig") == "DESKTOP" else "unclassified" if read.get("sig") is None else None


def fold(sets: list[tuple[str, str]], dest: str) -> dict:
    sample = {k: [] for k in KINDS}
    inshot = {k: [] for k in KINDS}
    sources = []
    for r_i, (src, shots) in enumerate(sets):
        with open(os.path.join(src, "reads.json"), encoding="utf-8") as f:
            meta = json.load(f)
        rows = {r["i"]: r for r in meta["reads"]}
        sources.append({"reads": os.path.abspath(os.path.join(src, "reads.json")), "recorded": meta.get("recorded"),
                        "shots": shots})
        for part in shots.split(","):
            a, b = (int(x) for x in part.split("-"))
            for i in range(a, b + 1):
                k = kind_of(rows[i])
                if k in inshot:
                    inshot[k].append((r_i, rows[i]))
                if i < b and k in sample and kind_of(rows[i + 1]) == k:
                    sample[k].append({"rec": r_i, "pair": [i, i + 1],
                                      "d": abs(rows[i + 1]["luma"] - rows[i]["luma"]),
                                      "gap_s": rows[i + 1]["t"] - rows[i]["t"],
                                      "screens": [rows[i]["screen"], rows[i + 1]["screen"]]})
    kinds = {}
    for k in KINDS:
        sm, ins = sample[k], inshot[k]
        n = len(sm)
        bound = max(x["d"] for x in sm) if sm else None
        fade = rd = None
        if ins:
            rd = min(ins, key=lambda kr: kr[1]["luma"] - kr[1]["luma_fade5"])
            fade = rd[1]["luma"] - rd[1]["luma_fade5"]
        ok = bound is not None and fade is not None and bound < fade
        kinds[k] = {
            "b_luma": bound, "n": n, "usable": n >= WILKS_N and ok,
            "check": {"fade_step": fade, "fade_step_read": None if rd is None else [rd[0], rd[1]["i"]],
                      "b_luma": bound, "margin": None if bound is None or fade is None else fade - bound, "ok": ok,
                      "what": "smallest change of a real transition: the recorded 5 % fade step, min over the "
                              "kind's in-shot reads of capture_luma(c) - capture_luma(round(0.95 c))"},
            "gap_s": {"min": min(x["gap_s"] for x in sm), "max": max(x["gap_s"] for x in sm)} if sm else None,
            "screens": sorted({x for p in sm for x in p["screens"]}),
            "sample": sm,
        }
    rec = {
        "rule": "rd15 brightness facet: busy iff |delta capture_luma| between two reads > b_luma of the screen "
                "kind (DESKTOP, unclassified; not LIVE); b_luma = max of n same-state in-shot read pairs (95/95 "
                "for n >= 59, §2.7), used only while below the kind's recorded 5 % fade step",
        "source": {"recordings": sources,
                   "how": "scripts/screen_idle_luma.py record + fold (in-shot ranges labelled on the contact "
                          "sheets: no fade, no cut, no input; visibly faded reads and one read on each side "
                          "left out)"},
        "kinds": kinds,
    }
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=1)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--n", type=int, default=150)
    r.add_argument("--out", required=True)
    f = sub.add_parser("fold")
    f.add_argument("--set", action="append", required=True, metavar="DIR=RANGES",
                   help="a recording directory and its in-shot read ranges, e.g. rec=0-6,14-47")
    f.add_argument("--dest", default=os.path.join(ROOT, "data", "ident", "screen_idle.json"))
    a = ap.parse_args(argv)
    if a.cmd == "record":
        record(a.n, a.out)
    else:
        rec = fold([tuple(x.rsplit("=", 1)) for x in a.set], a.dest)
        for k, m in rec["kinds"].items():
            c = m["check"]
            print(f"{k}: b_luma {m['b_luma']} from n = {m['n']} same-state pairs; recorded 5 % fade step "
                  f"{c['fade_step']} (read {c['fade_step_read']}); margin {c['margin']}; ok {c['ok']}; "
                  f"usable {m['usable']}")
        print(f"-> {a.dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
