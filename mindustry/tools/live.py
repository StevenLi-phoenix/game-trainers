"""在运行中的 Mindustry 里调用它自己的功能（native/jcall.cpp）。脚本都写死在这里。"""
import ctypes, json, mmap, struct, time
from pathlib import Path

import desk, inject

DLL = Path(__file__).resolve().parents[1] / "native" / "jcall2.dll"
CODE, REPLY = 16384, 32768


def run(body):
    """在游戏主线程里跑一段脚本：body 是函数体，用 return 给出结果（会转成 JSON）。通道只有一条，几个进程同时用要排队。"""
    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    lock = ctypes.c_void_p(k.CreateMutexW(None, False, "Local\\jcall2-turn"))
    k.WaitForSingleObject(lock, 15000)
    try:
        return ask(body)
    finally:
        k.ReleaseMutex(lock)
        k.CloseHandle(lock)


def ask(body):
    pid = desk.pid("mindustry")
    m = mmap.mmap(-1, 16 + CODE + REPLY, tagname=f"Local\\jcall2-{pid}")
    if struct.unpack_from("<i", m, 0)[0] != 1:
        inject.inject(pid, DLL)
        for _ in range(100):
            if struct.unpack_from("<i", m, 0)[0]:
                break
            time.sleep(0.02)
    if struct.unpack_from("<i", m, 0)[0] != 1:
        raise OSError("接不上游戏")
    code = """
var P = Packages, wait = new java.util.concurrent.CompletableFuture();
var job = function () { %s };
P.arc.Core.app.post(new java.lang.Runnable({ run: function () {
  try { wait.complete(new java.lang.String(JSON.stringify(job()))) } catch (e) { wait.complete(new java.lang.String('!' + e)) }
} }));
String(wait.get(5, java.util.concurrent.TimeUnit.SECONDS))
""" % body
    code = code.encode("ascii", "backslashreplace")  # 中文写成 \\uXXXX
    if len(code) >= CODE:
        raise ValueError("脚本太长")
    m[16:16 + CODE] = code.ljust(CODE, b"\0")
    n = struct.unpack_from("<i", m, 4)[0] + 1
    struct.pack_into("<i", m, 4, n)
    end = time.time() + 8
    while struct.unpack_from("<i", m, 8)[0] != n:
        if time.time() > end:
            raise OSError("游戏没回应")
        time.sleep(0.01)
    out = m[16 + CODE:].split(b"\0")[0].decode("utf-8", "replace")
    if not struct.unpack_from("<i", m, 12)[0] or out.startswith("!"):
        raise OSError("游戏里出错：" + out[:300])
    return json.loads(out)


RESEARCH = """
var V = P.mindustry.Vars, R = V.ui.research, all = P.mindustry.content.TechTree.all, node = null;
for (var i = 0; i < all.size; i++) if (String(all.get(i).content.name) == %s) { node = all.get(i); break }
if (!node) return {why: '科技树里没有它'};
if (!V.state.isCampaign()) return {why: '要在战役地图里才能研究'};
if (node.content.unlocked()) return {why: '已经解锁了'};
var call = function (who, name) {
  var ms = who.getClass().getDeclaredMethods();
  for (var k = 0; k < ms.length; k++) if (String(ms[k].getName()) == name && ms[k].getParameterCount() == 1) {
    ms[k].setAccessible(true);
    var a = java.lang.reflect.Array.newInstance(java.lang.Object, 1); a[0] = node;
    return ms[k].invoke(who, a);
  }
  throw '游戏里没有 ' + name;
};
R.rebuildItems();
if (R.root == null) R.switchTree(R.getPrefRoot());
if (String(call(R, 'selectable')) != 'true') return {why: '条件还没达成'};
if (String(call(R.view, 'canSpend')) != 'true') return {why: '一点对应的资源都没有'};
call(R.view, 'spend');
var left = [];
for (var q = 0; q < node.requirements.length; q++) {
  var n = node.requirements[q].amount - node.finishedRequirements[q].amount;
  if (n > 0) left.push([String(node.requirements[q].item.name), Number(n)]);
}
return {done: !!node.content.unlocked(), left: left, items: String(R.items)};
"""


def research(name):
    """和在科技树里点那个节点一样：游戏自己检查条件、扣资源、解锁；资源不够就先投进去一部分。"""
    return run(RESEARCH % json.dumps(name))


PROGRESS = """
var c = P.mindustry.Vars.content.getContentMap(), out = [], paid = [];
for (var i = 0; i < c.length; i++) for (var k = 0; k < c[i].size; k++) {
  var x = c[i].get(k);
  if (x instanceof P.mindustry.ctype.UnlockableContent && x.unlocked()) out.push(String(x.name));
}
var all = P.mindustry.content.TechTree.all;
for (var i = 0; i < all.size; i++) { var n = all.get(i);
  for (var q = 0; q < n.finishedRequirements.length; q++) if (n.finishedRequirements[q].amount > 0)
    paid.push([String(n.content.name), String(n.finishedRequirements[q].item.name), Number(n.finishedRequirements[q].amount)]);
}
return {has: out, paid: paid};
"""

STATE = """
var V = P.mindustry.Vars, s = V.state, t = V.player.team(), core = t.core(), out = {};
if (!s.isGame()) return {menu: true};
out.map = s.rules.sector ? String(s.rules.sector.name()) : String(s.map.name());
out.paused = !!s.isPaused(); out.wave = Number(s.wave); out.win = Number(s.rules.winWave);
out.next = s.rules.waves && s.rules.waveTimer ? Number(s.wavetime / 60) : null;
out.enemies = Number(s.enemies);
if (core) { out.core = [Number(core.tileX()), Number(core.tileY()), Number(core.health / core.maxHealth)]; out.items = [];
  for (var i = 0; i < V.content.items().size; i++) { var it = V.content.items().get(i), n = Number(core.items.get(it)); if (n > 0) out.items.push([String(it.name), n]) } }
out.units = {}; out.near = [];
var it = P.mindustry.gen.Groups.unit.iterator();
while (it.hasNext()) { var u = it.next(); if (u.team == t || u.inFogTo(t)) continue;
  out.units[String(u.type.name)] = (out.units[String(u.type.name)] || 0) + 1;
  out.near.push([String(u.type.name), Number(u.tileX()), Number(u.tileY())]) }
out.goals = [];
try { var o = s.rules.objectives.iterator(); while (o.hasNext()) { var g = o.next(); if (!g.qualified()) continue; var x = g.getClass().getMethod('text').invoke(g); if (x) out.goals.push(String(x)) } } catch (e) { out.goals.push('读不到：' + e) }
return out;
"""

AREA = """
var V = P.mindustry.Vars, C = P.arc.Core, s = V.state, t = V.player.team(), w = V.world, cam = C.camera;
if (!s.isGame()) return {menu: true};
var x1 = Math.max(0, Math.ceil((cam.position.x - cam.width / 2) / 8)), x2 = Math.min(w.width() - 1, Math.floor((cam.position.x + cam.width / 2) / 8));
var y1 = Math.max(0, Math.ceil((cam.position.y - cam.height / 2) / 8)), y2 = Math.min(w.height() - 1, Math.floor((cam.position.y + cam.height / 2) / 8));
var rows = [], builds = [], seen = {};
for (var y = y2; y >= y1; y--) { var row = [];
  for (var x = x1; x <= x2; x++) { var k = w.tile(x, y), b = k.build;
    if (s.rules.fog && !V.fogControl.isDiscovered(t, x, y)) { row.push('?'); continue }
    if (b && !(b.team != t && b.inFogTo(t))) { row.push('@' + String(b.block.name) + ':' + Number(b.rotation));
      if (!seen[b.id]) { seen[b.id] = 1; var e = {n: String(b.block.name), x: Number(b.tileX()), y: Number(b.tileY()), s: Number(b.block.size), r: Number(b.rotation), h: Number(b.health / b.maxHealth), own: b.team == t};
        if (b instanceof P.mindustry.world.blocks.defense.turrets.Turret.TurretBuild) e.ammo = Number(b.totalAmmo);
        if (b instanceof P.mindustry.world.blocks.ConstructBlock.ConstructBuild) e.n = String(b.current.name), e.making = Number(b.progress);
        builds.push(e) } }
    else if (k.solid()) row.push('#');
    else if (k.floor().isDeep()) row.push('~');
    else { var d = k.drop(); row.push(d ? String(d.name) : '.') }
  } rows.push(row) }
var a = cam.project(new P.arc.math.geom.Vec2(0, 0)).cpy(), z = cam.project(new P.arc.math.geom.Vec2(8, 8)).cpy();
var foes = [], it = P.mindustry.gen.Groups.unit.iterator();
while (it.hasNext()) { var u = it.next(); if (u.team == t || u.inFogTo(t)) continue;
  var ux = Number(u.tileX()), uy = Number(u.tileY()); if (ux >= x1 && ux <= x2 && uy >= y1 && uy <= y2) foes.push([String(u.type.name), ux, uy]) }
return {foes: foes, x1: x1, y2: y2, rows: rows, builds: builds, w: Number(C.graphics.getWidth()), h: Number(C.graphics.getHeight()), ox: Number(a.x), oy: Number(a.y), cell: Number(z.x - a.x)};
"""

SPOTS = """
var C = P.arc.Core, out = [], pts = %s, w = Number(C.graphics.getWidth()), h = Number(C.graphics.getHeight());
if (!P.mindustry.Vars.state.isGame()) return {menu: true};
var held = P.mindustry.Vars.control.input.block, o = held ? Number(held.offset) : 0; // 偶数大小的方块，游戏按左下角算格子
for (var i = 0; i < pts.length; i++) { var v = C.camera.project(new P.arc.math.geom.Vec2(pts[i][0] * 8 + o, pts[i][1] * 8 + o)).cpy();
  var x = Number(v.x), y = Number(v.y), hit = C.scene.hit(x, y, true);
  out.push([x * 1280 / w, (h - y) * 1280 / w, x >= 0 && y >= 0 && x < w && y < h, hit != null]) }
return {spots: out};
"""


PICK = """
var V = P.mindustry.Vars, b = V.content.block(%s), f = V.ui.hudfrag.blockfrag;
if (!V.state.isGame()) return {menu: true};
if (!b || !b.unlockedNow() || !b.isVisible() || !b.isPlaceable()) return {no: true};
f.currentCategory = b.category; V.control.input.block = b;
var core = V.player.team().core(), lack = [];
if (core && !V.state.rules.infiniteResources) for (var i = 0; i < b.requirements.length; i++) { var q = b.requirements[i];
  if (core.items.get(q.item) < q.amount) lack.push([String(q.item.name), Number(q.amount - core.items.get(q.item))]) }
return {size: Number(b.size), lack: lack};
"""

DROP = "P.mindustry.Vars.control.input.block = null; return true;"  # 手里选着方块时，右键只是取消选中，不会拆

OWN = """
var V = P.mindustry.Vars, r = %s, t = V.player.team(), out = [], seen = {};
if (!V.state.isGame()) return {menu: true};
for (var x = r[0]; x <= r[2]; x++) for (var y = r[1]; y <= r[3]; y++) { var k = V.world.tile(x, y), b = k ? k.build : null;
  if (!b || b.team != t || seen[b.id]) continue; seen[b.id] = 1;
  var c = b instanceof P.mindustry.world.blocks.ConstructBlock.ConstructBuild;
  out.push([Number(b.tileX()), Number(b.tileY()), String(c ? b.current.name : b.block.name), !!c]) }
return {own: out};
"""

CHECK = """
var V = P.mindustry.Vars, W = P.mindustry.world.blocks, t = V.player.team(), out = [];
if (!V.state.isGame()) return {menu: true};
var all = t.data().buildings, name = function (b) { return [String(b.block.name), Number(b.tileX()), Number(b.tileY())] };
for (var i = 0; i < all.size; i++) { var b = all.get(i), k = b.block;
  if (b.power && k.consumesPower && k.consPower && !k.consPower.buffered && b.power.status < 0.95) out.push(["power"].concat(name(b), [Number(b.power.status), Number(b.power.graph.getPowerProduced() * 60), Number(b.power.graph.getPowerNeeded() * 60)]));
  if (k instanceof W.production.Drill) {
    if (b.items.total() >= k.itemCapacity) { var near = 0;
      for (var j = 0; j < b.proximity.size; j++) if (b.proximity.get(j).block instanceof W.distribution.Conveyor || b.proximity.get(j).acceptItem(b, b.items.first())) near++;
      out.push(["full"].concat(name(b), [String(b.items.first().name), near])) }
    else if (b.dominantItem == null) out.push(["dry"].concat(name(b))) }
  else if (k instanceof W.distribution.Conveyor) {
    var f = b.front(); if (!f) out.push(["open"].concat(name(b), [Number(b.rotation), Number(b.items.total())]));
    else if (f.block instanceof W.distribution.Conveyor && (f.rotation + 2) % 4 == b.rotation) out.push(["head"].concat(name(b), [Number(b.rotation), Number(b.items.total())]));
    else if (f.block instanceof W.production.GenericCrafter && b.len > 0 && b.ys[b.len - 1] > 0.9 && !f.block.consumesItem(b.ids[b.len - 1])) out.push(["stuck"].concat(name(b), [String(b.ids[b.len - 1].name), String(f.block.name)])) }
  else if (k instanceof W.production.GenericCrafter) { var lack = [];
    for (var j = 0; j < k.consumers.length; j++) { var c = k.consumers[j];
      if (c instanceof P.mindustry.world.consumers.ConsumeItems) for (var m = 0; m < c.items.length; m++) if (b.items.get(c.items[m].item) < c.items[m].amount) lack.push(String(c.items[m].item.name)) }
    if (lack.length) out.push(["lack"].concat(name(b), lack));
    else if (k.outputItem && b.items.get(k.outputItem.item) >= k.itemCapacity) out.push(["full"].concat(name(b), [String(k.outputItem.item.name), 1])) }
  else if (k instanceof W.defense.turrets.ItemTurret && b.totalAmmo == 0) out.push(["ammo"].concat(name(b))) }
return {check: out};
"""

FACING = """
var V = P.mindustry.Vars, pts = %s, out = [];
for (var i = 0; i < pts.length; i++) { var k = V.world.tile(pts[i][0], pts[i][1]), b = k ? k.build : null;
  var c = b && b instanceof P.mindustry.world.blocks.ConstructBlock.ConstructBuild ? b.current : b ? b.block : null; out.push(c && c.rotate ? Number(b.rotation) : -1) }
return {facing: out};
"""

LAID = """
var V = P.mindustry.Vars, name = %s, pts = %s, t = V.player.team(), out = [], plans = V.player.unit().plans;
for (var i = 0; i < pts.length; i++) { var x = pts[i][0], y = pts[i][1], k = V.world.tile(x, y), b = k ? k.build : null, how = '';
  if (b && b.team == t && b.tileX() == x && b.tileY() == y) {
    if (b.block.name == name) how = 'done'; else if (b instanceof P.mindustry.world.blocks.ConstructBlock.ConstructBuild && b.current.name == name) how = 'making' }
  if (!how) for (var j = 0; j < plans.size; j++) { var p = plans.get(j); if (!p.breaking && p.x == x && p.y == y && p.block.name == name) how = 'plan' }
  if (!how && b) how = '#' + String(b instanceof P.mindustry.world.blocks.ConstructBlock.ConstructBuild ? b.current.name : b.block.name);
  if (!how && k) { var B = V.content.block(name), n = Number(B.size), o = Math.floor((n - 1) / 2); // 大方块：看它盖住的每一格
    for (var i2 = 0; i2 < n && !how; i2++) for (var j2 = 0; j2 < n && !how; j2++) { var c = V.world.tile(x - o + i2, y - o + j2);
      if (!c) how = '?out'; else if (c.build) how = '#' + String(c.build.block.name); else if (c.solid()) how = '?wall' }
    if (!how && B instanceof P.mindustry.world.blocks.production.Drill && !B.canPlaceOn(k, t, 0)) how = '?ore' }
  if (!how) how = !k ? '?out' : '?';
  out.push(how) }
return {laid: out};
"""


HINT = """
var V = P.mindustry.Vars, C = P.arc.Core, w = Number(C.graphics.getWidth()), h = Number(C.graphics.getHeight()), want = String(C.bundle.get('hint.skip')), got = null;
if (!V.state.isGame()) return {menu: true};
var words = function (e, out) { if (e instanceof P.arc.scene.ui.Label) out.push(String(e.getText())); if (e instanceof P.arc.scene.Group) { var k = e.getChildren(); for (var i = 0; i < k.size; i++) words(k.get(i), out) } return out };
var walk = function (e) { if (got || !e.visible) return;
  if (e instanceof P.arc.scene.ui.TextButton && String(e.getText()) == want) { var v = e.localToStageCoordinates(new P.arc.math.geom.Vec2(e.getWidth() / 2, e.getHeight() / 2));
    got = {x: v.x * 1280 / w, y: (h - v.y) * 1280 / w, text: words(e.parent.parent || e.parent, []).filter(function (t) { return t != want }).join('')}; return }
  if (e instanceof P.arc.scene.Group) { var k = e.getChildren(); for (var i = 0; i < k.size; i++) walk(k.get(i)) } };
walk(C.scene.root);
return {hint: got};
"""

LOOK = """
var V = P.mindustry.Vars, C = P.arc.Core, p = %s;
if (!V.state.isGame()) return {menu: true};
if (p) { V.control.input.panning = true; C.camera.position.set(p[0] * 8, p[1] * 8) } else V.control.input.panning = false;
return {ok: true};
"""


def hold(on):
    """定住镜头：它跟着机体滑动时算出来的坐标，点下去会偏一两格。返回原来是不是就定着。"""
    was = run("var V = P.mindustry.Vars; if (!V.state.isGame()) return {was: false}; var was = !!V.control.input.panning; V.control.input.panning = %s; return {was: was};" % ("true" if on else "false")).get("was")
    if on and not was:
        time.sleep(0.05)  # 等这一帧画完，坐标换算才跟上
    return was


def aim(points):
    """格子不在画面里或被界面挡住时，像玩家按住中键拖那样把镜头移过去；空着就回到自己的机体。返回移过之后的截图坐标。"""
    if not points:
        run(LOOK % "null")
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    mid = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    for dx, dy in ((0, 0), (0, -6), (-8, 0), (8, 0), (0, 6)):  # 正中也可能有提示框，换几个位置试
        run(LOOK % json.dumps([mid[0] + dx, mid[1] + dy]))
        time.sleep(0.12)
        pts = spots(points)
        if all(p[2] and not p[3] for p in pts):
            return pts
    return pts


def spots(points):
    """格子坐标 → 截图坐标：[(x, y, 在画面里吗, 被界面挡住吗)]"""
    r = run(SPOTS % json.dumps(points))
    if r.get("menu"):
        raise ValueError("现在不在地图里")
    return r["spots"]
