-- AC8 OP 机体：只在离线战役/自由任务里强化玩家武器，联机地图自动还原。
-- 改的是内存里的武器默认对象和难度表，游戏文件不动，退出即恢复原版。
local cfg = require("config")
local rules = require("rules")
local patcher = require("patcher")
local weapons = require("weapons")
local specials = require("specials")
local targeting = require("targeting")
local effects = require("effects")
local planes = require("planes")

local TABLE_PATH = "/Game/Datatables/Player/DT_WeaponSettings.DT_WeaponSettings"
local DIFFICULTY_PATH = "/Game/Datatables/Difficulty/DT_Difficulty.DT_Difficulty"
local TARGET_CLASS = "/Script/Live.LiveTargetSelectionComponent"
local VERBOSE_PATTERN = "_a0" -- 每类武器只详细记录基础型号，其余只记汇总

local function log(fmt, ...)
    local ok, s = pcall(string.format, fmt, ...)
    print("[AC8OP] " .. (ok and s or fmt) .. "\n")
end
local function valid(o)
    if o == nil then return false end
    local ok, v = pcall(function() return o:IsValid() end)
    return ok and v == true
end

local state = { active = false, ready = false, mission = false, failures = 0, plane = nil }

-- TargetDistanceLimit 是 3 元素静态数组，Lua 默认只能碰 [0]，这里给 [1][2] 各起一个名字
local customOk = {}
for i = 1, 2 do
    local ok, err = pcall(RegisterCustomProperty, {
        Name = "AC8OP_TargetDistanceLimit" .. i,
        Type = PropertyTypes.FloatProperty,
        BelongsToClass = TARGET_CLASS,
        OffsetInternal = { Property = "TargetDistanceLimit", RelativeOffset = 4 * i },
    })
    customOk[i] = ok
    if not ok then log("CUSTOM_PROPERTY_FAILED [%d] %s", i, tostring(err)) end
end

local function gameInstance()
    local engine = FindFirstOf("GameEngine")
    if not valid(engine) then return nil end
    local viewport = engine.GameViewport
    if not valid(viewport) then return nil end
    local world = viewport.World
    if not valid(world) then return nil end
    local gi = world.OwningGameInstance
    return valid(gi) and gi or nil
end

-- 让 GameInstance 引用武器类，避免关卡 GC 卸载后重新加载成原版数值
local function makeHolder()
    local gi = gameInstance()
    if not gi then return function() end, function() return -1 end end
    local refs, seen, added = gi.ReferencedObjects, {}, 0
    for i = 1, #refs do
        if valid(refs[i]) then seen[refs[i]:GetAddress()] = true end
    end
    return function(o)
        local a = o:GetAddress()
        if seen[a] then return end
        refs[#refs + 1] = o
        seen[a] = true; added = added + 1
    end, function() return added end
end

local function loadAll()
    local hold, heldCount = makeHolder()
    local loaded, missing = {}, {}
    for _, path in ipairs(weapons) do
        local ok, cls = pcall(function() return (LoadAsset(path)) end)
        if ok and not valid(cls) then cls = StaticFindObject(path) end
        if ok and valid(cls) then
            pcall(hold, cls)
            loaded[#loaded + 1] = { path = path, name = path:match("%.BP_plwp_(.+)_C$") or path:match("%.BP_(.+)_C$"), cls = cls }
        else
            missing[#missing + 1] = path:match("([^/%.]+)_C$") or path
        end
    end
    local tables = {}
    local paths = { TABLE_PATH, DIFFICULTY_PATH }
    for _, t in ipairs(planes.targets(cfg, specials)) do paths[#paths + 1] = t.path end
    for _, path in ipairs(paths) do
        local ok, t = pcall(function() return (LoadAsset(path)) end)
        if ok and valid(t) then tables[path] = t; pcall(hold, t) else missing[#missing + 1] = path:match("([^%.]+)$") end
    end
    return loaded, missing, tables, heldCount()
end

-- fn(key, object, weapon)；数据表的行没有 weapon，用 key 前缀区分
local function eachTarget(fn)
    local loaded, missing, tables, held = loadAll()
    for _, w in ipairs(loaded) do
        local ok, cdo = pcall(function() return w.cls:GetCDO() end)
        if ok and valid(cdo) then
            fn("weapon:" .. w.name, cdo, w)
        else missing[#missing + 1] = w.name .. "(CDO)" end
    end
    local function rows(path, prefix, names)
        local dt = tables[path]
        if not dt then return end
        local okNames, list = pcall(function() return names or dt:GetRowNames() end)
        if not okNames or #list == 0 then missing[#missing + 1] = prefix .. "(行名)"; return end
        for _, row in ipairs(list) do
            local ok, r = pcall(function() return dt:FindRow(row) end)
            if ok and r then fn(prefix .. row, r, nil) else missing[#missing + 1] = prefix .. row end
        end
    end
    rows(TABLE_PATH, "row:", { "C.STORY", "EASY" }) -- 其余行是联机用的 _ON，不碰
    rows(DIFFICULTY_PATH, "difficulty:", nil)
    for _, m in ipairs(planes.each(cfg, specials, function(path) return tables[path] end, function(key, o) fn(key, o, nil) end)) do
        missing[#missing + 1] = m
    end
    return #loaded, missing, held
end

local function concat(a, b)
    local r = {}
    for _, x in ipairs(a) do r[#r + 1] = x end
    for _, x in ipairs(b or {}) do r[#r + 1] = x end
    return r
end

local function rulesFor(key, object, w)
    if key:find("^difficulty:") then return rules.difficulty(cfg) end
    if key:find("^ammo:") then return rules.specialAmmo(cfg) end
    if key:find("^flight:") then return rules.flight(cfg.PLANES[key:match("^flight:([^:]+)")] or {}) end
    if not w then
        local base, salvo = rules.difficultyRow(cfg)
        return concat(base, salvo)
    end
    if w.path:find("/UavWeapon/", 1, true) then return rules.uavLaser(cfg) end
    local list = rules.reload(cfg)
    local ok, homing = pcall(function() return object.bIsHoming end)
    if w.path:find("/MSL/Player/", 1, true) and ok and homing == true then
        local isMsl = w.path:find("/Player/MSL/", 1, true) ~= nil
        local salvo = not w.name:find("^mpbm") and (not isMsl or cfg.MSL_SALVO)
        list = concat(list, rules.missile(rules.forWeapon(cfg, w.name, state.plane), salvo, w.name:find("agm", 1, true) ~= nil))
    elseif w.name:find("^4uav") then
        list = concat(list, rules.uav(cfg))
    end
    return list
end

local function applyAll(reason)
    local t0 = os.clock()
    local written, okCount, failed, missiles = 0, 0, 0, 0
    local count, missing, held = eachTarget(function(key, object, w)
        local list = rulesFor(key, object, w)
        if #list > 2 and w then missiles = missiles + 1 end
        local r = patcher.apply(key, object, list)
        written, okCount, failed = written + r.written, okCount + r.ok, failed + #r.failed
        local quiet = (key:find("^ammo:") or key:find("^flight:")) and not key:find(":L1$") -- 每个升级等级一份，只详细记第 1 级
        if #r.changes > 0 and not quiet and (not w or w.name:find(VERBOSE_PATTERN, 1, true) or w.path:find("/UAV/", 1, true)) then
            log("  %s: %s", key, table.concat(r.changes, ", "))
        end
        for _, f in ipairs(r.failed) do log("  FIELD_FAILED %s.%s", key, f) end
    end)
    state.active = true
    state.failures = failed + #missing
    if #missing > 0 then log("MISSING %s", table.concat(missing, ", ")) end
    log("APPLIED reason=%s weapons=%d/%d missiles=%d verified=%d written=%d failed=%d missing=%d held=%d ms=%d",
        reason, count, #weapons, missiles, okCount, written, failed, #missing, held, math.floor((os.clock() - t0) * 1000))
end

local function restoreAll(reason)
    if not state.active then return end
    state.active = false
    local n, bad = 0, 0
    eachTarget(function(key, object)
        local c, f = patcher.restore(key, object)
        n = n + c; bad = bad + #f
    end)
    log("RESTORED reason=%s fields=%d failed=%d", reason, n, bad)
end

local function playerPawn()
    local gi = gameInstance()
    if not gi then return nil end
    local players = gi.LocalPlayers
    if not players or #players < 1 or not valid(players[1]) then return nil end
    local pc = players[1].PlayerController
    if not valid(pc) then return nil end
    local pawn = pc.Pawn
    return valid(pawn) and pawn or nil
end

-- 机体组件随每次出击/复活/换机重建，所以按机体地址变化来补，平时每秒只比较一次地址
local lastPawn, pawnTries = 0, 0
local function patchPawn()
    if not state.active then return end
    local pawn = playerPawn()
    if not pawn then return end
    local addr = pawn:GetAddress()
    if addr ~= lastPawn then
        lastPawn, pawnTries = addr, 0
        -- 换了机体就按这架的 PLANES 设置重算导弹参数
        local short = pawn:GetFullName():match("BP_PlayerPlane_%w+_(.-)_C ")
        if short and short ~= state.plane then
            local before = state.plane
            state.plane = short
            if cfg.PLANES[short] or (before and cfg.PLANES[before]) then applyAll("plane-" .. short) end
        end
    end
    if pawnTries >= 5 then return end -- 前 5 秒重复核对，盖过机体自身的延迟初始化
    pawnTries = pawnTries + 1
    local function one(name, list)
        local ok, comp = pcall(function() return pawn[name] end)
        if not ok or not valid(comp) then
            if pawnTries == 5 then log("PAWN_COMPONENT_MISSING %s", name) end
            return
        end
        if name == "TargetSelectionComponent" and pawnTries == 1 then
            local okRead, s = pcall(function()
                return string.format("limits=[%s,%s,%s] rangeLimitM=%s", comp.TargetDistanceLimit,
                    comp.AC8OP_TargetDistanceLimit1, comp.AC8OP_TargetDistanceLimit2, comp.TargetRangeLimitInMeter)
            end)
            log("PAWN %s %s", pawn:GetFullName():match("^(%S+)") or "?", okRead and s or "读取失败")
        end
        local r = patcher.apply("pawn:" .. name, comp, list)
        if #r.changes > 0 then log("PAWN_PATCHED try=%d %s", pawnTries, table.concat(r.changes, ", ")) end
        if pawnTries == 5 then for _, f in ipairs(r.failed) do log("PAWN_FIELD_FAILED %s.%s", name, f) end end
    end
    if customOk[2] then one("TargetSelectionComponent", rules.targetSelection(cfg)) end
    one("PlayerWeaponActivator", rules.weaponActivator(cfg))
    -- 直接写结构体里的字段（整体写回一个表在实机上不生效）；每次都从组件重新取，回读才是真实值
    local ok, act = pcall(function() return pawn.PlayerWeaponActivator end)
    if ok and valid(act) then
        local r = patcher.apply("pawn:ShotRotation", setmetatable({}, {
            __index = function(_, k) return act.MainWeaponShotAdjustRotation[k] end,
            __newindex = function(_, k, v) act.MainWeaponShotAdjustRotation[k] = v end,
        }), rules.shotRotation(cfg))
        if #r.changes > 0 then log("PAWN_PATCHED try=%d ShotRotation %s", pawnTries, table.concat(r.changes, ", ")) end
        if pawnTries == 5 then for _, f in ipairs(r.failed) do log("PAWN_FIELD_FAILED ShotRotation.%s", f) end end
    end
end

local function guarded(what, fn, ...)
    local ok, err = pcall(fn, ...)
    if not ok then log("ERROR %s: %s", what, tostring(err)) end
end

RegisterInitGameStatePreHook(function(context)
    if not state.ready then return end
    local ok, name = pcall(function() return context:get():GetFullName() end)
    if not ok or type(name) ~= "string" then return end
    if name:find("/OnlineMode/", 1, true) then
        state.mission = false
        guarded("restore", restoreAll, "online-map")
    elseif name:find("/Game/Maps/Ingame/", 1, true) then
        log("MISSION %s", name:match("/Game/Maps/Ingame/([^:%.]+)") or name)
        lastPawn = 0
        state.mission = true
        effects.reset()
        guarded("apply", applyAll, "mission")
    else
        state.mission = false
    end
end)

ExecuteInGameThreadAfterFrames(2, function()
    state.ready = true
    guarded("apply", applyAll, "startup")
end)

-- 实时调参：配置文件内容变了就重新应用。新值从原版数值重算，调大调小都行；写错了保留上一份
local scriptDir = debug.getinfo(1, "S").source:gsub("^@", ""):gsub("[^/\\]+$", "")
local configPath = scriptDir .. "config.lua"
local function readFile(path)
    local f = io.open(path, "rb")
    if not f then return nil end
    local text = f:read("a")
    f:close()
    return text
end
local function readConfig() return readFile(configPath) end

-- 逻辑模块热更新：rules / targeting 改完存盘即生效，出错保留旧逻辑
local modules = {
    { file = "rules.lua", apply = function(m) rules = m end },
    { file = "targeting.lua", apply = function(m) targeting = m end },
    { file = "effects.lua", apply = function(m) effects = m end },
    { file = "planes.lua", apply = function(m) planes = m end },
}
for _, m in ipairs(modules) do m.text = readFile(scriptDir .. m.file) end
local function watchModules()
    for _, m in ipairs(modules) do
        local text = readFile(scriptDir .. m.file)
        if text and text ~= "" and text ~= m.text then
            m.text = text
            local chunk, err = load(text, m.file, "t")
            local ok, new = false, err
            if chunk then ok, new = pcall(chunk) end
            if ok and type(new) == "table" then
                m.apply(new)
                log("CODE_RELOADED %s", m.file)
                if state.active then applyAll("code"); lastPawn = 0 end
            else log("CODE_REJECTED %s %s", m.file, tostring(new)) end
        end
    end
end
local configText = readConfig()
if not configText then log("LIVE_CONFIG_UNAVAILABLE %s", configPath) end
local function watchConfig()
    local text = readConfig()
    if not text or text == "" or text == configText then return end
    configText = text
    local chunk, err = load(text, "config.lua", "t", {})
    local ok, new = false, err
    if chunk then ok, new = pcall(chunk) end
    if not ok or type(new) ~= "table" then log("CONFIG_REJECTED %s", tostring(new)); return end
    local diff = {}
    for k, old in pairs(cfg) do
        if new[k] == nil or type(new[k]) ~= type(old) then log("CONFIG_REJECTED %s 缺失或类型不对", k); return end
        if type(old) ~= "table" and new[k] ~= old then diff[#diff + 1] = string.format("%s %s->%s", k, tostring(old), tostring(new[k])) end
    end
    for k, v in pairs(new) do cfg[k] = v end -- 新增的键也收进来
    log("CONFIG_RELOADED %s", #diff > 0 and table.concat(diff, ", ") or "(列表变更)")
    if state.active then applyAll("config"); lastPawn = 0 end
end

LoopInGameThreadWithDelay(1000, function()
    guarded("config", watchConfig)
    guarded("modules", watchModules)
    guarded("pawn", patchPawn)
end)

local targetingErrors = 0
LoopInGameThreadWithDelay(100, function()
    if not state.active or not state.mission or targetingErrors >= 5 then return end
    local ok, err = pcall(function()
        local pawn = playerPawn()
        if pawn then targeting.tick(cfg, pawn, log) end
    end)
    if not ok then -- 连续出错就停掉，避免刷屏；热更新 targeting.lua 后重新启用
        targetingErrors = targetingErrors + 1
        log("ERROR targeting(%d/5): %s", targetingErrors, tostring(err))
    end
end)
modules[2].apply = function(m) targeting = m; targetingErrors = 0 end

local effectErrors = 0
LoopInGameThreadWithDelay(100, function()
    if not state.active or not state.mission or effectErrors >= 5 then return end
    local ok, err = pcall(function()
        local pawn = playerPawn()
        if pawn then effects.tick(cfg, pawn, log) end
    end)
    if not ok then
        effectErrors = effectErrors + 1
        log("ERROR effects(%d/5): %s", effectErrors, tostring(err))
    end
end)
modules[3].apply = function(m) effects = m; effectErrors = 0 end

log("LOADED v0.7.17 range=%skm targets=%s speed=%skm/h life=%ss reload=%ss", cfg.LOCK_RANGE_KM, cfg.MAX_TARGETS,
    cfg.MISSILE_SPEED_KMH, cfg.MISSILE_LIFE_SEC, cfg.RELOAD_SEC)
