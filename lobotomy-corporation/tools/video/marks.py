"""仅在画面外缘画成对的同色刻度。默认不猜旧 trace 缺失的纵坐标。"""
from __future__ import annotations

import math
from bisect import bisect_left

from .captions import ASS, POINTERS
from .common import ass_time, read_rows

MAX_GAP = .45  # 5 Hz，允许漏一个样本
WIDTH, HEIGHT, TOP = 1600, 900, 90


def project(camera, point):
    """Unity 左下原点，sx/sy 用相机像素，回退公式仅适用于无旋转、全屏正交投影。"""
    if point.get("visible") is not True:
        return None
    width, height = camera.get("width"), camera.get("height")
    if not width or not height or width <= 0 or height <= 0:
        return None
    if point.get("sx") is not None and point.get("sy") is not None:
        u, v = point["sx"]/width, point["sy"]/height
    elif (camera.get("ortho", 0) > 0 and camera.get("aspect", 0) > 0
          and not camera.get("rotated") and all(k in obj for k in ("x","y") for obj in (camera,point))):
        u = .5 + (point["x"] - camera["x"]) / (2*camera["ortho"]*camera["aspect"])
        v = .5 + (point["y"] - camera["y"]) / (2*camera["ortho"])
    else:
        return None
    if not (0 <= u < 1 and 0 <= v < 1):
        return None
    return u*WIDTH, TOP+(1-v)*HEIGHT


def continuous(a, b):
    if b.get("cut") or b.get("shot") != a.get("shot") or b.get("a") != a.get("a"):
        return False
    if not 0 < b["w"] - a["w"] <= MAX_GAP:
        return False
    if "frame" in a and "frame" in b and b["frame"] <= a["frame"]:
        return False
    x, y = a["camera"], b["camera"]
    if x.get("shot") != y.get("shot") or y.get("cut"):
        return False
    if any(x.get(k) != y.get(k) for k in ("width", "height")):
        return False
    size = min(x.get("ortho",0), y.get("ortho",0))
    return (size > 0 and abs(x["ortho"]-y["ortho"]) < size*.23
            and math.hypot(x["x"]-y["x"], x["y"]-y["y"]) < size*.35)


def points(row, wanted):
    return {(p["kind"],p["id"]): project(row["camera"],p) for p in row.get("points",[])
            if (p["kind"],p["id"]) in wanted}


def intervals(cues, view, origin):
    """只读一次旁路文件。只留解说区间的镜头和目标，切镜两侧绝不连线。"""
    ends = [v["end"] for v in cues]
    last = None
    for line, curr in view:
        if curr.get("k","view") != "view":
            continue
        if last and curr["w"] < last["w"]:
            raise ValueError(f"view:{line} 时间倒退")
        if last and continuous(last, curr):
            left, right = last["w"]-origin, curr["w"]-origin
            i = bisect_left(ends,left)
            while i < len(cues) and cues[i]["start"] < right:
                cue = cues[i]
                lo, hi = max(left, cue["start"]), min(right, cue["end"])
                ids = [(obj["kind"],obj["id"]) for obj in cue["targets"]]
                p0, p1 = points(last,ids), points(curr,ids)
                for j, key in enumerate(ids):
                    if cue["targets"][j].get("sidebar_only"):
                        continue
                    a,b = p0.get(key),p1.get(key)
                    if not a or not b or hi-lo < .01 or math.dist(a,b) > 350:
                        continue
                    def xy(t):
                        return tuple(round(u + (v-u)*(t-left)/(right-left), 2) for u,v in zip(a,b))
                    yield dict(cue=cue["cue"], target=key, slot=j, start=round(lo,2), end=round(hi,2),
                               p0=xy(lo), p1=xy(hi), lines=[line-1,line])
                i += 1
        last = curr


def marks(day, script, path):
    ass = ASS()
    if not path:
        return ass.render(), []
    if day.meta["mode"] != "录像":
        raise ValueError("view 只和真实录像墙钟对应，不允许套到排练时间轴")
    segments = list(intervals(script.voice, read_rows(path), day.meta["video_start"]))
    for seg in segments:
        j = seg["slot"]
        color = POINTERS[j]
        def move(x,y,u,v,w,h):
            tag = rf"{{\an7\move({int(x)},{int(y)},{int(u)},{int(v)})\p1\1c&H{color}&}}"
            shape = f"m 0 0 l {w} 0 {w} {h} 0 {h}" + r"{\p0}"
            ass.events.append(f"Dialogue: 5,{ass_time(seg['start'])},{ass_time(seg['end'])},Body,,0,0,0,,{tag}{shape}")
        x0,y0 = seg["p0"]
        x1,y1 = seg["p1"]
        # 同一坐标的两个目标也占不同的轨道，所有色条都在游戏外。
        move(max(0,min(1582,x0-9)),73+4*j,max(0,min(1582,x1-9)),73+4*j,18,4)
        move(1601+4*j,y0-9,1601+4*j,y1-9,4,18)
    return ass.render(), segments
