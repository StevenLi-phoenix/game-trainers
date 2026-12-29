"""用 lupa(Lua 5.4) 跑真正的 mod 脚本，UE4SS API 用模拟对象代替。
运行: uv run --with lupa python tests/test_mod.py"""
import pathlib, sys
from lupa.lua54 import LuaRuntime

ROOT = pathlib.Path(__file__).resolve().parent.parent
# 合成数值，不是游戏数据：挑几种武器给出与默认值不同的参数，其中有的比 Mod 更强，用来检查“只往强了改”
BASE = {
    "BP_plwp_8aam_a0": dict(MaxLoadedCount=8, PotentialTargets=8, bFireAllInOneShot=1, bMultipleLockOn=1, MultipleLockOnMaxNum=1, LoadTime=30.0),
    "BP_plwp_8agm_a0": dict(MaxLoadedCount=8, PotentialTargets=8, bFireAllInOneShot=1, bMultipleLockOn=1, LoadTime=30.0),
    "BP_plwp_4aam_a0": dict(MaxLoadedCount=4, bFireAllInOneShot=1, LockonRange=400000.0, LoadTime=15.0),
    "BP_plwp_qaam_a0": dict(LockonAngle=120.0, MaxHomingAngle=150.0, MaxRotationAngle=200.0),
    "BP_plwp_hvaa_a0": dict(SpeedMaximum=300000.0, Acceleration=90000.0, LockonInitialSpeed=9000.0, LockonMaximumSpeed=9000.0),
    "BP_plwp_laam_a0": dict(LifeTime=20.0, LockonRange=1000000.0, Acceleration=30000.0),
    "BP_plwp_lasm_a0": dict(LifeTime=90.0),
}
BOOL = {"bFireAllInOneShot", "bIsHoming", "bMultipleLockOn", "bCanUseSameSlot"}
INT = {"MaxLoadedCount", "PotentialTargets", "MultipleLockOnMaxNum"}
# 其余武器共用的模拟默认值（同样是合成数值）
DEFAULT = dict(LoadTime=6.0, VolleyRestInterval=0.0, bIsHoming=False, HomingForesightAmount=0.0, PotentialTargets=4,
    bMultipleLockOn=False, MultipleLockOnMaxNum=4, LockonAngle=40.0, LockonRange=200000.0, TargetSelectionMidRange=1000000.0,
    LockonInitialSpeed=60.0, LockonMaximumSpeed=60.0, LockonDelayBetweenSeekers=0.0, LockonReductionInCloud=0.0,
    LockonRangeReductionInCloud=0.2, HomingReductionInCloud=0.3, HomingCloudThreshold=0.3, MaxHomingAngle=75.0, MaxRotationAngle=40.0,
    AccelerationDelayFromStart=0.0, HomingDelayFromStart=0.0, ReducedHomingDuration=0.0, SpeedMaximum=90000.0,
    Acceleration=12000.0, bCanUseSameSlot=False, bFireAllInOneShot=False, MaxLoadedCount=2, LifeTime=9.0, Damage=40.0, InitialDropSpeed=0.0, TrailTime=5.0, ReducedHomingRotationAngle=30.0)
MSL = dict(DEFAULT, bIsHoming=True, LockonAngle=32.5)

MOCK = r"""
logs, sched, loops, hooks = {}, {}, {}, {}
function print(s) logs[#logs+1] = s end
PropertyTypes = { FloatProperty = { Name = "FloatProperty" } }
custom = {}
function RegisterCustomProperty(t) custom[t.Name] = t end
local addr = 1000
-- strict: 访问不存在的字段返回 nil，写不存在的字段报错，与 UE4SS 一致的失败面
function obj(fields, name)
  addr = addr + 1; local a = addr
  local function zero() return { X = 0, Y = 0, Z = 0 } end
  local m = { K2_GetActorLocation = zero, GetVelocity = zero, IsValid = function() return true end, GetAddress = function() return a end, GetFullName = function() return name or "?" end }
  return setmetatable({}, { __index = function(_, k) if m[k] then return m[k] end return fields[k] end,
    __newindex = function(_, k, v)
      assert(fields[k] ~= nil, "no field " .. tostring(k))
      if readonly and readonly[k] then return end
      if type(fields[k]) == "number" and math.type(fields[k]) == "float" then v = string.unpack("f", string.pack("f", v)) end
      if math.type(fields[k]) == "integer" then assert(math.type(v) == "integer", "int field got float " .. k) end
      fields[k] = v end }), fields
end
assets = {}
function LoadAsset(p) loads = (loads or 0) + 1; return assets[p] end
function StaticFindObject(p) return assets[p] end
refs = {}
pawnRef = nil
local pc = setmetatable({ IsValid = function() return true end }, { __index = function(_, k) if k == "Pawn" then return pawnRef end end })
local lp = { IsValid = function() return true end, PlayerController = pc }
local gi = { IsValid = function() return true end, ReferencedObjects = refs, LocalPlayers = { lp } }
local V = { IsValid = function() return true end }
engine = { IsValid = V.IsValid, GameViewport = { IsValid = V.IsValid, World = { IsValid = V.IsValid, OwningGameInstance = gi } } }
function FindFirstOf(n) assert(n == "GameEngine"); return engine end
function RegisterInitGameStatePreHook(f) hooks[#hooks+1] = f end
function ExecuteInGameThreadAfterFrames(n, f) sched[#sched+1] = f end
function LoopInGameThreadWithDelay(n, f) loops[#loops+1] = f end
function newMap(path) for _, f in ipairs(hooks) do f({ get = function() return obj({}, path) end }) end end
function tick() for _, f in ipairs(loops) do f() end end
"""

def build(drop=None, **over):
    lua = LuaRuntime(unpack_returned_tuples=True)
    lua.execute(MOCK)
    lua.globals().package.path = str(ROOT / "mod/Scripts/?.lua").replace("\\", "/")
    for k, v in over.items():
        lua.execute('require("config").%s = %s' % (k, {True: "true", False: "false"}.get(v, v)))
    g, fields = lua.globals(), {}
    mk = lua.eval("function(p, f, n) local o, raw = obj(f, n); local cls = obj({}, p); local get = o; "
                  "local mt = getmetatable(cls); local old = mt.__index; mt.__index = function(t, k) if k == 'GetCDO' then return function() return get end end return old(t, k) end; "
                  "assets[p] = cls; return raw end")
    def conv(d):
        t = lua.table()
        for k, v in d.items():
            t[k] = bool(v) if k in BOOL else int(v) if k in INT else float(v)
        return t
    for p in lua.eval('(require("weapons"))').values():
        n = p.rsplit(".", 1)[1][:-2]
        if drop and drop in n: continue
        homing = "/MSL/Player/" in p and "rkt" not in n
        base = BASE.get(n) or BASE.get(n[:-2] + "a0") or {}
        if "4uav" in n: base = dict(base, DecelerationDistance=3500.0, DecelerationDistance_Ground=2500.0, DecelerationSpeed=1000.0, DecelerationSpeed_Ground=2000.0, AttackTime=7.7)
        if "uavwp" in n: base = dict(base, LifeTime=6.8, Damage=20.0, DamageInterval=0.65)
        fields[n] = mk(p, conv({**(MSL if homing else DEFAULT), **base}), n)
    rows = {}
    for r, rng in (("C.STORY", 3000.0), ("EASY", 2000.0)):
        rows[r] = lua.eval("function(t) local o, raw = obj(t); rowobj = rowobj or {}; rowobj['%s'] = o; return raw end" % r)(conv(dict(
            LoadTime=4.0, LockonRangeInMeters=rng, TargetSelectionMidRangeInMeters=10000.0, LockonAngle=40.0, LockonInitialSpeed=60.0,
            LockonMaximumSpeed=60.0, LockonReductionInCloud=0.0, LockonRangeReductionInCloud=0.2, HomingReductionInCloud=0.3,
            HomingCloudThreshold=0.3, LifeTime=9.0, SpeedMaxKmph=4000.0, AccelerationKmph=500.0, MaxRotationAngle=60.0, MaxHomingAngle=80.0,
            HomingForesightAmount=0.2, PotentialTargets=4, bMultipleLockOn=False, MultipleLockOnMaxNum=4)))
    lua.execute("""local t = obj({}, 'DT'); local mt = getmetatable(t); local old = mt.__index
      mt.__index = function(s, k) if k == 'FindRow' then return function(_, r) return rowobj[r] end end return old(s, k) end
      assets['/Game/Datatables/Player/DT_WeaponSettings.DT_WeaponSettings'] = t""")
    lua.execute("""diff = {}; local rowobj2 = {}
      for _, n in ipairs({'CASUAL','EASY','NORMAL','ACE'}) do rowobj2[n], diff[n] = obj({ bEnableMainWeaponUnlimitedLoadCount = (n == 'CASUAL') }) end
      local t = obj({}, 'DT2'); local mt = getmetatable(t); local old = mt.__index
      mt.__index = function(s, k) if k == 'FindRow' then return function(_, r) return rowobj2[r] end end
        if k == 'GetRowNames' then return function() return {'CASUAL','EASY','NORMAL','ACE'} end end return old(s, k) end
      assets['/Game/Datatables/Difficulty/DT_Difficulty.DT_Difficulty'] = t""")
    lua.execute("""ammo = {}
      for _, p in ipairs((require("specials"))) do
        local raws, rowsT, names, levelsT = {}, {}, {}, {}
        for i = 0, 2 do local n = p.plane .. (i > 0 and "_" .. i or ""); names[#names + 1] = n; raws[n] = {}
          local infos = {}
          for s = 1, 4 do local o, raw = obj({ SpWeaponLoadCount1 = 30, SpWeaponLoadCount2 = 16 }); infos["SPWeaponInfo" .. s] = o; raws[n][s] = raw end
          local ff = { SpeedMax = 2850.0, SpeedBreak = 3150.0, AcceleR = 3.0, DeceleR = 4.0, DeceleR_LowSpeed = 4.0 }
          local G, X = { [0] = 50, 200, 400, 700, 1000, 1400, 1800, 2200, 2600, 3150 }, { [0] = 0, 100, 200, 240, 260, 280, 250, 220, 180, 120 }
          for gi = 0, 9 do ff["SpeedGraph" .. gi] = G[gi] + 0.0; ff["SpeedRot" .. gi] = { X = X[gi] + 0.0, Y = 100.0, Z = 150.0 } end
          local fo, fraw = obj(ff); infos.FlightEnginePlayerParameter = fo
          flights = flights or {}; flights[n] = fraw
          levelsT[#levelsT + 1] = infos end
        -- 实机结构（取自游戏的反射定义）：行 -> LevelParameter 数组 -> 每级一份 SPWeaponInfoN / FlightEnginePlayerParameter
        rowsT[p.plane] = setmetatable({}, { __index = function(_, k) if k == "LevelParameter" then return levelsT end error("no property " .. tostring(k)) end })
        local t = obj({}, 'P'); local mt = getmetatable(t); local old = mt.__index
        mt.__index = function(s, k) if k == 'FindRow' then return function(_, r) return rowsT[r] end end
          if k == 'GetRowNames' then return function() return { p.plane } end end
          return old(s, k) end
        assets[p.table] = t; ammo[p.plane] = raws
      end""")
    lua.execute('dofile("%s")' % str(ROOT / "mod/Scripts/main.lua").replace("\\", "/"))
    return lua, fields, rows

def snap(fields): return {n: {k: v for k, v in f.items() if isinstance(v, (int, float, bool))} for n, f in fields.items()}
def logs(lua): return [s.strip() for s in lua.globals().logs.values()]
def startup(lua): lua.execute("for _, f in ipairs(sched) do f() end")

def test_values():
    lua, f, rows = build(); startup(lua)
    for n in ("BP_plwp_msl_a0", "BP_plwp_hcaa_a0", "BP_plwp_8aam_a0", "BP_plwp_qaam_a0", "BP_plwp_laam_r0", "BP_plwp_lagm_a0"):
        w = f[n]
        assert w["LockonRange"] == 5000000 and w["TargetSelectionMidRange"] == 5000000, n
        assert w["MaxLoadedCount"] == 8 and w["PotentialTargets"] == 8 and w["bMultipleLockOn"] is True and w["bFireAllInOneShot"] is True, n
        q = "qaam" in n
        assert w["LifeTime"] == 60 and w["SpeedMaximum"] >= 124999 and w["LockonAngle"] == 180, n
        assert w["MaxRotationAngle"] == (900 if q else 400) and w["ReducedHomingRotationAngle"] == (200 if q else 60) and abs(w["ReducedHomingDuration"] - (0.35 if q else 2.5)) < 1e-6, n
        assert w["InitialDropSpeed"] == -8000 and abs(w["AccelerationDelayFromStart"] - (0.15 if q else 0.35)) < 1e-6 and w["LockonDelayBetweenSeekers"] == 0, n
        assert w["TrailTime"] == 20, n
        assert abs(w["LoadTime"] - 0.05) < 1e-6, n
    assert f["BP_plwp_4aam_a0"]["LoadTime"] < 0.051 and f["BP_plwp_ugb_a0"]["LoadTime"] < 0.051 and f["BP_plwp_ecm_a0"]["LoadTime"] < 0.051
    assert f["BP_plwp_rkt_a0"]["SpeedMaximum"] == DEFAULT["SpeedMaximum"] or f["BP_plwp_rkt_a0"]["SpeedMaximum"] < 100000  # 非制导只去冷却
    assert f["BP_plwp_mpbm_x0"]["MaxLoadedCount"] == 2  # MPBM 不齐射
    for r in rows.values():
        assert r["LockonRangeInMeters"] == 50000 and r["SpeedMaxKmph"] == 4500 and r["LockonAngle"] == 180 and r["PotentialTargets"] == 8
    a = [s for s in logs(lua) if "APPLIED" in s][0]
    assert "weapons=68/68" in a and "failed=0 missing=0" in a, a

def test_agm():
    lua, f, _ = build(); startup(lua)
    for n in ("BP_plwp_8agm_a0", "BP_plwp_6agm_a0", "BP_plwp_4agm_a0", "BP_plwp_4agm_r0", "BP_plwp_lagm_a0", "BP_plwp_lagm_r0"):
        w = f[n]
        assert w["LockonInitialSpeed"] == 5400 and w["LockonMaximumSpeed"] == 5400 and w["LockonDelayBetweenSeekers"] == 0, n
        assert w["LockonAngle"] == 180 and w["LockonRange"] == 5000000 and w["MaxLoadedCount"] == 8 and w["bFireAllInOneShot"] is True, n
        assert abs(w["Acceleration"] - 4000 / 0.036) < 1, n
    assert abs(f["BP_plwp_4aam_a0"]["Acceleration"] - 900 / 0.036) < 1 and f["BP_plwp_laam_a0"]["Acceleration"] < 34000  # 空空弹不跟着变

def test_plane_x40():
    lua, f, _ = build(); startup(lua); g = lua.globals(); fl = {k: dict(v.items()) for k, v in g.flights.items()}
    x = g.flights["PP0016_x40a"]; assert abs(x["SpeedGraph9"] - 6631.6) < 1 and x["SpeedGraph5"] == 1400 and x["SpeedRot9"]["X"] == 560 and x["SpeedRot6"]["Y"] == 280 and x["SpeedRot5"]["X"] == 280 and x["SpeedRot9"]["Z"] == 150
    assert g.flights["PP0011_typn"]["SpeedRot9"]["X"] == 120
    for k, v in fl.items():
        if k.startswith("PP0016_x40a"): assert v["SpeedMax"] == 6000 and abs(v["SpeedBreak"] - 6630) < 1 and abs(v["AcceleR"] - 12.0) < 1e-4 and abs(v["DeceleR"] - 20.0) < 1e-4 and abs(v["DeceleR_LowSpeed"] - 8.0) < 1e-4
        else: assert v["SpeedMax"] == 2850 and abs(v["AcceleR"] - 3.0) < 1e-6, k
    m, q = f["BP_plwp_msl_a0"], f["BP_plwp_qaam_a0"]; g.newMap("GM /Game/Maps/Ingame/Mission028/L.L:PersistentLevel.GM")
    fly = lambda n: (lua.execute("pawnRef = obj({}, 'BP_PlayerPlane_%s_C /Game/x')" % n), g.tick())
    fly("PP0016_x40a"); assert abs(m["SpeedMaximum"] - 250000) < 1 and m["MaxRotationAngle"] == 900 and abs(m["ReducedHomingDuration"] - 1.3) < 1e-6 and q["ReducedHomingRotationAngle"] == 200  # 武器覆盖优先于机体覆盖
    fly("PP0011_typn"); assert abs(m["SpeedMaximum"] - 125000) < 1 and m["MaxRotationAngle"] == 400
    assert "ERROR" not in "\n".join(logs(lua))
    g.newMap("GM /Game/OnlineMode/Maps/X.X"); assert g.flights["PP0016_x40a"]["SpeedRot9"]["X"] == 120 and g.flights["PP0016_x40a"]["SpeedGraph9"] == 3150 and g.flights["PP0016_x40a"]["SpeedMax"] == 2850 and abs(g.flights["PP0016_x40a"]["AcceleR"] - 3.0) < 1e-6

def test_uav():
    lua, f, _ = build(); before = snap(f)["BP_plwp_4uav_x0"]; startup(lua); w = f["BP_plwp_4uav_x0"]
    assert w["MaxLoadedCount"] == 8 and w["PotentialTargets"] == 8 and w["bCanUseSameSlot"] is True and w["LockonAngle"] == 180 and w["LockonInitialSpeed"] == 5400
    assert w["LockonRange"] == 3000000 and abs(w["SpeedMaximum"] - 2400 / 0.036) < 1 and w["LifeTime"] == 60 and w["AttackTime"] == 60 and w["MaxRotationAngle"] == 300 and w["Acceleration"] == before["Acceleration"] and w["DecelerationDistance"] == 2000 and abs(w["DecelerationSpeed"] - 1157407.4) < 1 and w["DecelerationDistance_Ground"] == 2500 and w["DecelerationSpeed_Ground"] == 2000 and w["MaxHomingAngle"] == 180
    for k in ("InitialDropSpeed", "Damage", "HomingDelayFromStart"): assert w[k] == before[k], k
    lua.globals().newMap("GM /Game/OnlineMode/Maps/X.X"); assert w["DecelerationDistance"] == 3500 and w["DecelerationSpeed"] == 1000
    lua, f, _ = build(UAV_COUNT=4); startup(lua); assert f["BP_plwp_4uav_x0"]["bCanUseSameSlot"] is False

def test_uav_laser():
    lua, f, _ = build(); before = snap(f)["BP_uavwp_tls"]; startup(lua); w = f["BP_uavwp_tls"]
    assert w["LifeTime"] == 60 and {k: v for k, v in snap(f)["BP_uavwp_tls"].items() if k != "LifeTime"} == {k: v for k, v in before.items() if k != "LifeTime"}
    lua.globals().newMap("GM /Game/OnlineMode/Maps/X.X"); assert abs(w["LifeTime"] - 6.8) < 1e-6

def test_infinite_msl():
    lua, f, _ = build(); d = lua.globals().diff; get = lambda: {k: v["bEnableMainWeaponUnlimitedLoadCount"] for k, v in d.items()}
    before = get(); startup(lua); assert all(get().values())
    lua.globals().newMap("GM /Game/OnlineMode/Maps/X.X"); assert get() == before and before["ACE"] is False

def test_infinite_special_only_listed():
    lua, f, _ = build(); startup(lua); am = lua.globals().ammo; hit = set()
    def scan(want):
        for plane, raws in am.items():
            for row, slots in raws.items():
                for s, r in slots.items():
                    big = r["SpWeaponLoadCount1"] == 9999 and r["SpWeaponLoadCount2"] == 9999
                    assert big or (r["SpWeaponLoadCount1"], r["SpWeaponLoadCount2"]) == (30, 16)
                    if big: hit.add((plane, s))
    scan(True)
    laam = {("PP0011_typn", 2), ("PP0008_j39e", 3), ("PP0014_rflm", 3), ("PP0023_f14d", 1), ("PP0029_m31b", 1)}
    aam = {("PP0004_f15c", 1), ("PP0005_f22a", 2), ("PP0007_f18c", 1), ("PP0011_typn", 1), ("PP0017_mr2k", 2), ("PP0019_ea36", 2),
           ("PP0024_f18f", 2), ("PP0028_su35", 1), ("PP0032_f18e", 1), ("PP0037_su30sm_L001", 1)}
    agm = {("PP0001_a10c", 1), ("PP0006_f35c", 3), ("PP0008_j39e", 2), ("PP0009_su34", 1), ("PP0011_typn", 3), ("PP0013_a06e", 1), ("PP0015_su25", 1),
           ("PP0020_m29a", 3), ("PP0022_f16c", 3), ("PP0028_su35", 2), ("PP0031_e06b", 2), ("PP0016_x40a", 1)}  # 末项是 X-40 的 UAVT
    assert hit == laam | aam | agm, hit ^ (laam | aam | agm)
    assert "ERROR" not in "\n".join(logs(lua))
    hit.clear(); lua.globals().newMap("GM /Game/OnlineMode/Maps/X.X"); scan(False); assert not hit

def test_never_weaker():
    lua, f, _ = build(); before = snap(f); startup(lua); after = snap(f)
    up = ["LockonRange", "LockonAngle", "LifeTime", "SpeedMaximum", "Acceleration", "MaxHomingAngle", "MaxLoadedCount", "PotentialTargets"]
    for n in before:
        for k in up:
            if n == "BP_plwp_4uav_x0" and k == "SpeedMaximum": continue  # 无人机故意降速，才能咬在目标后面
            assert after[n][k] >= before[n][k] - 1e-3, (n, k)
        assert after[n]["Damage"] == before[n]["Damage"]
        assert after[n]["LoadTime"] <= before[n]["LoadTime"] + 1e-6

def test_idempotent_and_online_restore():
    lua, f, rows = build(); orig, orow = snap(f), snap(rows); startup(lua); mid = snap(f)
    lua.globals().newMap("GM /Game/Maps/Ingame/Mission001/L.L:PersistentLevel.GM")
    assert snap(f) == mid and "written=0" in [s for s in logs(lua) if "reason=mission" in s][0]
    lua.globals().newMap("GM /Game/OnlineMode/Maps/CompetitiveCoop/C_001/L.L:PersistentLevel.GM")
    for n in orig:
        for k, v in orig[n].items(): assert f[n][k] == v or abs(f[n][k] - v) <= abs(v) * 1e-5, (n, k, f[n][k], v)
    for r in orow: assert all(abs(float(rows[r][k]) - float(v)) < 1e-2 for k, v in orow[r].items())
    lua.globals().newMap("GM /Game/Maps/Ingame/Mission002/L.L:PersistentLevel.GM"); assert snap(f) == mid

def test_pawn():
    lua, f, _ = build(); startup(lua)
    lua.execute("""function plane() local ts, raw = obj({ TargetDistanceLimit = 300000.0, AC8OP_TargetDistanceLimit1 = 600000.0, AC8OP_TargetDistanceLimit2 = 900000.0, TargetRangeLimitInMeter = 15000.0 })
      local rot = { Pitch = 7.0, Yaw = 0.0, Roll = 0.0 }; local wa, raw2 = obj({ FlareReloadTime = 30.0, MainWeaponShotAdjustRotation = rot, ActiveWeapons = {} }); pawnRef = obj({ TargetSelectionComponent = ts, PlayerWeaponActivator = wa }, 'BP_PlayerPlane_X_C /Game/x'); return raw, raw2 end""")
    a, b = lua.globals().plane(); lua.globals().tick()
    assert a["AC8OP_TargetDistanceLimit2"] == 5000000 and a["TargetDistanceLimit"] == 300000 and a["TargetRangeLimitInMeter"] == 50000 and b["FlareReloadTime"] == 1
    assert b["MainWeaponShotAdjustRotation"]["Pitch"] == 80 and b["MainWeaponShotAdjustRotation"]["Yaw"] == 0
    a["AC8OP_TargetDistanceLimit2"] = 900000.0; lua.globals().tick(); assert a["AC8OP_TargetDistanceLimit2"] == 5000000  # 机体延迟初始化覆盖后补回
    c, _ = lua.globals().plane(); lua.globals().tick(); assert c["AC8OP_TargetDistanceLimit2"] == 5000000  # 换机/复活
    lua.globals().newMap("GM /Game/OnlineMode/Maps/X.X"); d, _ = lua.globals().plane(); lua.globals().tick(); assert d["AC8OP_TargetDistanceLimit2"] == 900000
    assert lua.globals().custom["AC8OP_TargetDistanceLimit2"]["OffsetInternal"]["RelativeOffset"] == 8

def test_failures_are_logged():
    lua, f, _ = build(drop="hvaa"); lua.execute("readonly = { LoadTime = true }"); startup(lua)
    L = "\n".join(logs(lua))
    assert "MISSING" in L and "hvaa" in L and "FIELD_FAILED" in L and "回读不一致" in L and "ERROR" not in L
    assert f["BP_plwp_msl_a0"]["LockonRange"] == 5000000  # 单字段失败不影响其他字段

def test_msl_single():
    lua, f, rows = build(MSL_SALVO=False); startup(lua)
    m = f["BP_plwp_msl_a0"]; assert m["MaxLoadedCount"] == 2 and m["bFireAllInOneShot"] is False and m["LockonRange"] == 5000000
    assert rows["EASY"]["PotentialTargets"] == 4 and f["BP_plwp_hcaa_a0"]["MaxLoadedCount"] == 8

SCENE = """
function scene(n, hp)  -- n 个目标，血量 hp
  T, W, switched = {}, {}, {}
  for i = 1, n do local h = hp; T[i] = obj({ hp = h }, 'target' .. i); local mt = getmetatable(T[i]); local old = mt.__index
    mt.__index = function(s, k) if k == 'GetHealth' then return function() return old(s, 'hp') end end
      if k == 'IsAir' then return function() return AIR == true or (type(AIR) == 'number' and i > AIR) end end return old(s, k) end end
  sel = T[1]
  local comp = obj({ TargetDistanceLimit = 1.0, AC8OP_TargetDistanceLimit1 = 1.0, AC8OP_TargetDistanceLimit2 = 1.0, TargetRangeLimitInMeter = 1.0, TargetCandidates = T })
  local mt = getmetatable(comp); local old = mt.__index
  mt.__index = function(s, k) if k == 'GetSelectedTarget' then return function() return sel end end
    if k == 'SelectTarget' then return function(_, forced, t) sel = t; switched[#switched + 1] = t:GetFullName() end end return old(s, k) end
  local act = obj({ FlareReloadTime = 30.0, MainWeaponShotAdjustRotation = { Pitch = 0.0, Yaw = 0.0, Roll = 0.0 }, ActiveWeapons = W, SpawnedWeapons = {} })
  pawnRef = obj({ TargetSelectionComponent = comp, PlayerWeaponActivator = act }, 'BP_PlayerPlane_X_C /Game/x')
end
function fire(i, dmg) W[#W + 1] = obj({ TargetToHome = T[i], Damage = dmg, bHasIgnited = true }, 'BP_plwp_8agm_a0_C x') end
function launch(class)  -- 带 Niagara 组件的导弹，时间流速只能走函数
  local d = 1.0; local fx = obj({}, 'fx'); local mt = getmetatable(fx); local old = mt.__index
  mt.__index = function(s, k) if k == 'SetCustomTimeDilation' then return function(_, v) d = v end end
    if k == 'GetCustomTimeDilation' then return function() return d end end
    if k == 'GetAsset' then return function() return obj({}, 'NiagaraSystem /Game/VFX/NS_Smoke.NS_Smoke') end end return old(s, k) end
  W[#W + 1] = obj({ Damage = 80.0, InitialDropSpeed = -8000.0, SpeedMaximum = 1.0, FireParticles_Niagara = fx }, class .. ' x'); return function() return d end
end
function selected() return sel:GetFullName() end
clock = 100; os.clock = function() clock = clock + 1; return clock end
"""

def scene(n, hp, **over):
    lua, f, _ = build(**over); startup(lua); lua.execute(SCENE); g = lua.globals()
    g.newMap("GM /Game/Maps/Ingame/Mission028/L.L:PersistentLevel.GM"); g.scene(n, hp); return lua, g

def test_skip_engaged():
    lua, g = scene(20, 60.0)
    g.tick(); assert g.selected() == "target1"  # 没开火不换
    for i in range(1, 9): g.fire(i, 80.0)
    g.tick(); assert g.selected() == "target9", g.selected()  # 直接跳到后 8 个的开头，而不是只挪一格
    for i in range(9, 17): g.fire(i, 80.0)
    g.tick(); assert g.selected() == "target17"
    for i in range(17, 21): g.fire(i, 80.0)
    g.tick(); assert g.selected() == "target17"  # 全都有导弹在飞：不动
    assert "accepted=true" in "\n".join(logs(lua)) and "ERROR" not in "\n".join(logs(lua))

def test_trail():
    lua, g = scene(3, 60.0); a, b = g.launch("BP_plwp_msl_a0_C"), g.launch("BP_plwp_msl_a0_C"); g.tick()
    assert a() == 0.25 and b() == 0.25
    L = [s for s in logs(lua) if "FIRED" in s]; assert len(L) == 1 and "fx=NS_Smoke" in L[0] and "dilation=0.25" in L[0], L
    lua, g = scene(3, 60.0, TRAIL_SLOWMO=1); a = g.launch("BP_plwp_msl_a0_C"); g.tick(); assert a() == 1.0

def test_uav_trace():
    lua, g = scene(3, 60.0); lua.execute("""
      pos = 1000000
      local function fnobj(o, fns) local mt = getmetatable(o); local old = mt.__index; mt.__index = function(s, k) if fns[k] then return fns[k] end return old(s, k) end; return o end
      local function vec(f) return function() return { X = f(), Y = 0, Z = 0 } end end
      fnobj(T[1], { K2_GetActorLocation = vec(function() return 0 end), GetVelocity = vec(function() return 25000 end) })
      uav, uraw = obj({ TargetToHome = T[1], Damage = 1.0, SpeedMaximum = 208333.0 }, 'BP_plwp_4uav_x0_C x')
      W[1] = fnobj(uav, { K2_GetActorLocation = vec(function() return pos end), GetVelocity = vec(function() return 200000 end) })
      W[2] = obj({ TargetToHome = T[2], Damage = 80.0, SpeedMaximum = 125000.0 }, 'BP_plwp_msl_a0_C x')""")
    g.tick(); L = "\n".join(logs(lua)); assert "UAV t=" in L and "dist=10000m speed=7200 target=900" in L and "ERROR" not in L, L[-500:]

def test_skip_air_vs_ground():
    lua, g = scene(20, 60.0); lua.execute("AIR = true")
    for i in range(1, 9): g.fire(i, 80.0)
    g.tick(); assert g.selected() == "target1"  # 对空默认不跳过
    lua, g = scene(20, 60.0, SKIP_ENGAGED_AIR=True); lua.execute("AIR = true"); g.fire(1, 80.0); g.tick(); assert g.selected() == "target2"
    lua, g = scene(4, 60.0); lua.execute("AIR = 2"); g.fire(1, 80.0); g.fire(2, 80.0)  # 3、4 号是飞机
    g.tick(); assert g.selected() == "target1"  # 地面都打过了，也不会跳去锁飞机

def test_skip_keeps_boss():
    lua, g = scene(5, 1000.0)
    for _ in range(8): g.fire(1, 80.0)
    g.tick(); assert g.selected() == "target1"  # 640 伤害打不死 1000 血，继续锁
    for _ in range(5): g.fire(1, 80.0)
    g.tick(); assert g.selected() == "target2"

def test_skip_off_and_menu():
    lua, g = scene(20, 60.0, SKIP_ENGAGED_GROUND=False); g.fire(1, 80.0); g.tick(); assert g.selected() == "target1"
    lua, g = scene(20, 60.0); g.newMap("GM /Game/Maps/Menu/Hangar.H"); g.fire(1, 80.0); g.tick(); assert g.selected() == "target1"

def live(lua, tmp, text):
    tmp.write_text(text, encoding="utf-8"); lua.globals().tick()

def test_live_config():
    import shutil, tempfile
    global ROOT
    keep, d = ROOT, pathlib.Path(tempfile.mkdtemp(dir=ROOT / "tests"))
    try:
        shutil.copytree(ROOT / "mod", d / "mod"); (d / "tests").mkdir(); ROOT = d
        lua, f, _ = build(); before = snap(f); startup(lua); m = f["BP_plwp_msl_a0"]; c = d / "mod/Scripts/config.lua"; t = c.read_text(encoding="utf-8")
        live(lua, c, t.replace("MISSILE_SPEED_KMH   = 4500", "MISSILE_SPEED_KMH   = 7200").replace("VERTICAL_LAUNCH     = true", "VERTICAL_LAUNCH     = false").replace("MSL_SALVO           = true", "MSL_SALVO           = false"))
        assert abs(m["SpeedMaximum"] - 200000) < 1 and m["InitialDropSpeed"] == 0 and m["MaxLoadedCount"] == before["BP_plwp_msl_a0"]["MaxLoadedCount"], dict(m.items())
        live(lua, c, "return { oops"); assert abs(m["SpeedMaximum"] - 200000) < 1
        live(lua, c, "return { LOCK_RANGE_KM = 1 }"); assert m["LockonRange"] == 5000000
        live(lua, c, t); assert abs(m["SpeedMaximum"] - 125000) < 1 and m["MaxLoadedCount"] == 8 and m["InitialDropSpeed"] == -8000
        r = d / "mod/Scripts/rules.lua"; src = r.read_text(encoding="utf-8")
        live(lua, r, src.replace("cfg.MISSILE_SPEED_KMH / 0.036", "9000 / 0.036")); assert abs(m["SpeedMaximum"] - 250000) < 1
        live(lua, r, "local x = ("); assert abs(m["SpeedMaximum"] - 250000) < 1 and "CODE_REJECTED rules.lua" in "\n".join(logs(lua))
        L = "\n".join(logs(lua)); assert L.count("CONFIG_REJECTED") == 2 and L.count("CONFIG_RELOADED") == 2 and "ERROR" not in L, L[-900:]
    finally:
        ROOT = keep; shutil.rmtree(d)

if __name__ == "__main__":
    bad = 0
    for n, t in list(globals().items()):
        if n.startswith("test_"):
            try: t(); print("PASS", n)
            except Exception as e: bad += 1; print("FAIL", n, type(e).__name__, e)
    sys.exit(bad)
