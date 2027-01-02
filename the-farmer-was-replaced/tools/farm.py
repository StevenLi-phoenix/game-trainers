"""游戏操控器。在工作目录里用：python farm.py <命令>
  state                 资源、可解锁项（带价格）、是否在运行、错误
  tree                  整棵科技树
  run [文件名]          运行本目录的某个 .py（连同它 import 的文件），默认 main
  stop                  停止运行
  json                  原样返回状态 JSON（items、unlocks、running、errors、output），给 python 工具解析用
  newwindow             点一次游戏的“+”新开代码窗口（返回窗口总数）
  unlock <名字>         花资源解锁/升级一项
  wait <秒> [物品 数量]  等待（最多 120 秒）；程序停了、出错、或物品达到数量时提前返回
  wait <秒> 可买 <解锁名>   该项资源攒够就返回
  wait <秒> 输出 <文字>     程序打印出这段文字就返回
  log                   游戏里 print/报错的最近输出
  shot                  截图到 shot.png
  sim <文件名...> [--minutes M] [--seeds K] [--unlock 名=级] [--item 名=数]
                        离线模拟器：几秒内算出代码在 M 分钟（默认 3）里能产多少。默认用当前的解锁和物品；
                        可给多个文件对比；--unlock/--item 假设将来的状态。不动真游戏。
"""
import json, os, re, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
WORK = Path(__file__).resolve().parent
N = int((WORK / "instance.txt").read_text())
PORT = 47900 + N


def flash(read):
    """闪框只是给人看的，坏了不影响操作。"""
    try:
        sys.path.append(os.environ["LLM_DESK_TOOLS"])
        import snap
        snap.flash("farmer", read)
    except Exception:
        pass


def call(path):
    if path in ("/state", "/ach", "/shot"):
        flash(path != "/shot")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=40) as r:
            s = json.loads(r.read().decode("utf-8"))
            for k in ("errors", "output", "error"):  # 去掉游戏的富文本标签
                if s.get(k):
                    s[k] = re.sub(r"</?(noparse|color|font|b|i|u|size|mark)(=[^<>]*)?>", "", s[k])
            return s
    except Exception as e:
        sys.exit(f"连不上游戏（{e}）。游戏可能被用户关掉了：把进度记进 NOTES.md 后结束。")


def record(event):
    event["t"] = round(time.time())
    with open(WORK.parent / "trace.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def fmt(d):
    return " ".join(f"{k}={v:g}" for k, v in d.items()) or "无"


def show(s, tree=False, full=True):
    if not s.get("ok"):
        print("失败:", s.get("error")); return
    print(f"运行中: {'是' if s['running'] else '否'}  农场边长: {s['world_size']}  科技进度: {s['done_levels']}/{s['total_levels']}")
    print("物品:", fmt(s["items"]))
    lines = []
    for u in s["unlocks"]:
        if not tree and not u["open"]:
            continue
        mark = "可买" if u["open"] and u["affordable"] else ("待攒" if u["open"] else ("满级" if u["level"] >= u["max"] else "锁着"))
        extra = f" 前置={u['parent']}" if tree and u["parent"] else ""
        extra += f" 还要={u['requires']}" if u["requires"] else ""
        lines.append(f"  [{mark}] {u['name']} {u['level']}/{u['max']} 价格: {fmt(u['cost'])}{extra}  文档:{u['docs']}")
    cache = WORK / "last-unlocks.txt"
    old = cache.read_text("utf-8").splitlines() if cache.exists() else []
    if not tree:
        cache.write_text("\n".join(lines), "utf-8")
    changed = lines if full or os.environ.get("GAME_FULL") else [l for l in lines if l not in old]
    print(*changed, sep="\n") if changed else print("  可解锁项和上次一样（要看全部用 state）")
    if s.get("errors"):
        print("代码错误:", s["errors"])
    if s.get("output"):
        print("输出(尾部):", s["output"][-800:])


def check_save():
    """代码由游戏里的操控口直接从本目录读（只读要跑的和它 import 的），这里只确认没在用户的档上。"""
    if call("/state").get("save") != "DeepSeek":
        sys.exit("游戏当前不是 DeepSeek 存档位，拒绝运行。")


SIM = os.environ.get("TFWR_SIM", "")  # tfwr-sim.exe 的路径，见 README
GAME = (WORK / "game.txt").read_text("utf-8").strip()


# 离线模拟器只会本体的地面部分；碰到采矿 DLC 的函数和东西，它只报看不懂的错或给出不对的结果
DLC_CODE = re.compile(r"\b(dig|jump|push|can_push|get_pos_z|get_hardness|get_stability|prospect_iron|prospect_quartz)\s*\("
                      r"|\bItems\.(Bamboo|Block|Coal|Dynamite|Iron|Mushroom|Quartz|Rice)\b"
                      r"|\bEntities\.(Bamboo|Dynamite|Rice|Treasure|Underground_Treasure)\b"
                      r"|\bUnlocks\.(Bamboo|Coal|Debug_Place|Dynamite|Iron|Jump|Mining|Mushrooms|Ore_Boost|Petrified_Pumpkins|Prospecting|Pyramid|Quartz|Rice|Special_Soils|Treasure_Map|Underground_Senses)\b")


def sim(a):
    if not SIM:
        sys.exit("没装离线模拟器（环境变量 TFWR_SIM 没设），直接 run 到真游戏里量。")
    files, minutes, seeds, unlock, item = [], 3.0, 1, [], []
    it = iter(a)
    for x in it:
        if x == "--minutes":
            minutes = float(next(it))
        elif x == "--seeds":
            seeds = int(next(it))
        elif x == "--unlock":
            unlock.append(next(it).split("="))
        elif x == "--item":
            item.append(next(it).split("="))
        else:
            files.append(x if x.endswith(".py") else x + ".py")
    s = call("/state")
    start = {"unlocks": {u["name"]: u["level"] for u in s["unlocks"] if u["level"]}, "items": s["items"]}
    start["unlocks"].update({k: int(v) for k, v in unlock})
    start["items"].update({k: float(v) for k, v in item})
    # 模拟器的解锁写法是 "名字_等级"（debug 开头的直接写名字）
    (WORK / "sim_start.json").write_text(json.dumps({"items": start["items"], "unlocks": [
        k if k.startswith("debug") else f"{k}_{v}" for k, v in start["unlocks"].items()]}), "utf-8")
    for name in files:
        path = WORK / name
        code = "\n".join(l.split("#")[0] for l in path.read_text("utf-8").splitlines()) if path.exists() else ""
        hit = DLC_CODE.search(code)
        if hit:
            print(f"{name}: 没模拟。离线模拟器只支持地面（本体）玩法，不支持采矿 DLC（代码里用了 {hit[0].rstrip('( ')}）。这类代码直接 run 到真游戏里量。")
            continue
        args = [SIM, str(WORK / name), "--simulation", str(WORK / "sim_start.json"), "--json", "--game-root", GAME,
                "--seed", "1", "--count", str(seeds), "--jobs", "2", "--max-simulated-ns", str(int(minutes * 60e9))]
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=300)
        try:
            out = json.loads(r.stdout)
        except ValueError:
            print(name, "模拟失败:", (r.stderr or r.stdout)[-800:]); continue
        runs = out.get("runs", [out])
        bad = next((x for x in runs if "simulated_seconds" not in x), None)
        if bad is not None:  # 脚本本身出错时没有时长和产出，把模拟器给的原因原样给出
            print(name, "模拟没跑起来:", json.dumps(bad, ensure_ascii=False)[:800]); continue
        gain, secs = {}, 0.0
        for run in runs:
            secs += run["simulated_seconds"]
            for k, v in run["items"].items():
                gain[k] = gain.get(k, 0) + v["value"] - start["items"].get(k, 0)
        gain = {k: round(v / max(secs, 1e-9) * 60, 1) for k, v in gain.items() if abs(v) > 1e-9}
        err = runs[0].get("error")
        print(f"{name}: 模拟 {secs / len(runs):.0f}s × {len(runs)} 种子，状态 {runs[0].get('status')}" + (f"，错误 {json.dumps(err, ensure_ascii=False)}" if err else ""))
        print("  每分钟净产:", fmt(gain))
        if runs[0].get("output"):
            print("  输出(尾部):", " | ".join(runs[0]["output"][-8:])[-600:])
        record({"cmd": "sim", "file": name, "per_minute": gain, "status": runs[0].get("status")})


# 挖矿 DLC（appid 4521700）的成就，取自 Steam 本地成就定义里的分组
DLC_ACHIEVEMENTS = set((
    "BAMBOO_FARMER BAMBOO_MASTER BIG_BAMBOO_FARMER BIG_BLOCK_MINER BIG_BLOCK_PLACER BIG_COAL_MINER "
    "BIG_DYNAMITE_MINER BIG_IRON_MINER BIG_MUSHROOM_MINER BIG_PETRIFIED_PUMPKIN_MINER BIG_QUARTZ_MINER "
    "BIG_REACH_ACCUMULATED_DEPTH BIG_RICE_FARMER BLOCK_MASTER BLOCK_MINER BLOCK_PLACER COAL_MINER "
    "COLOR_BLOCK_PLACER DYNAMITE_MAX_OPTIMAL DYNAMITE_MINER DYNAMITE_OPTIMAL EXPLOSIVE_DRILL "
    "FIND_TREASURE_MAP IRON_MINER MINE_BLOCK MINE_COAL MINE_DYNAMITE MINE_IRON MINE_MUSHROOM MINE_QUARTZ "
    "MINING_HELMET_UNSAFE MUSHROOM_MINER MUSHROOM_STARTUM_SKIP MUSHROOM_STRATUM_OPTIMAL "
    "PETRIFIED_PUMPKIN_MINER PLACE_BLOCK PLANT_BAMBOO PROSPECTING PUSH_MUSHROOM_BLOCKED PYRAMID_RESTORER "
    "QUARTZ_MINER REACH_ACCUMULATED_DEPTH REACH_DEPTH REACH_HEIGHT RESTORE_COLOR_PYRAMID "
    "RESTORE_MAX_PYRAMID RESTORE_PYRAMID RICE_FARMER RICE_TERRACE TILL_ROCK TREASURE_MAP_FINDER "
    "TREASURE_OPTIMAL "
).split())


# 要把成绩传到公开排行榜才有的两个成就，不算进目标
SKIPPED = {"COMPETITIVE_FARMING", "FULL_AUTOMATION"}


def main(a):
    cmd = a[0] if a else "state"
    if cmd == "help":
        return print(__doc__)
    if cmd in ("state", "tree"):
        show(call("/state"), cmd == "tree")
    elif cmd == "run":
        name = a[1].removesuffix(".py") if len(a) > 1 else "main"
        check_save()
        s = call("/run?name=" + urllib.parse.quote(name))
        record({"cmd": "run", "file": name, "ok": s.get("ok"), "error": s.get("error"),
                "code": (WORK / f"{name}.py").read_text("utf-8") if (WORK / f"{name}.py").exists() else None})
        show(s, full=False)
    elif cmd == "json":
        state = call("/state")
        state.pop("camera", None)  # 调镜头用的，和打游戏无关
        print(json.dumps(state, ensure_ascii=False))
    elif cmd == "newwindow":
        print(call("/newwindow"))
    elif cmd == "stop":
        print(call("/stop"))
    elif cmd == "unlock":
        s = call("/unlock?name=" + urllib.parse.quote(a[1]))
        record({"cmd": "unlock", "name": a[1], **s})
        print(json.dumps(s, ensure_ascii=False))
        if not s.get("ok"):
            u = call("/state")["unlocks"]
            print("现在能解锁的名字:", " ".join(x["name"] for x in u if x["open"]) or "无")
    elif cmd == "wait":
        end = time.time() + min(float(a[1]), 120)  # 太久会让人以为卡死
        first = s = call("/state")
        while time.time() < end:
            if not s["running"] or s["errors"] or "Error:" in s["output"]:
                break
            if len(a) > 3:
                if a[2] == "可买":
                    hit = any(u["name"] == a[3] and u["open"] and u["affordable"] for u in s["unlocks"])
                elif a[2] == "输出":
                    hit = a[3] in s["output"]
                else:
                    hit = s["items"].get(a[2], 0) >= float(a[3])
                if hit:
                    break
            time.sleep(min(5, max(0.5, end - time.time())))
            s = call("/state")
        gain = {k: round(v - first["items"].get(k, 0), 2) for k, v in s["items"].items() if v != first["items"].get(k, 0)}
        if len(a) > 3 and a[2] not in ("可买", "输出"):  # 盯的那一项放最前面，截断输出也看得到
            print(f"{a[2]}={s['items'].get(a[2], 0):g}（目标 {float(a[3]):g}）")
        print("期间变化:", fmt(gain))
        show(s, full=False)
    elif cmd == "ach":
        l = call("/ach")["achievements"]
        if not call("/state").get("mining_dlc"):  # 没装 DLC 时它的成就拿不到，不列
            l = [x for x in l if x["id"] not in DLC_ACHIEVEMENTS]
        l = [x for x in l if x["id"] not in SKIPPED]
        print(f"已拿 {sum(x['got'] for x in l)}/{len(l)}")
        for x in l:
            if not x["got"]:
                print(f"- {x['id']}：{x['name']}｜{x['desc']}")
    elif cmd == "log":
        print(call("/state")["output"])
    elif cmd == "sim":
        sim(a[1:])
    elif cmd == "shot":
        r = call("/shot")
        time.sleep(2)
        print(r.get("path", r))
    else:
        print(f"没有 {cmd!r} 这个命令。")
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
