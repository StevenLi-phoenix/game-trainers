-- 每枚打出去的导弹：放慢尾烟粒子的时间流速，让烟停留更久；并抽样记录实机参数。支持实时热更新。
-- Niagara 组件的时间流速没有可写字段，只能对每个实例调用函数。
local M = {}

local function valid(o)
    if o == nil then return false end
    local ok, v = pcall(function() return o:IsValid() end)
    return ok and v == true
end

local done, sampled, samples = {}, {}, 0
-- 各跟踪一架无人机、一枚导弹
local traces = {}
local isUavAt, traceError = {}, false -- 地址 -> 是不是无人机

local function resetTraces()
    traces = { uav = { tag = "UAV", last = 0, lines = 0, seen = false }, msl = { tag = "MSL", last = 0, lines = 0, seen = false } }
    isUavAt, traceError = {}, false
end
resetTraces()

local function speedKmh(actor)
    local v = actor:GetVelocity()
    return math.sqrt(v.X ^ 2 + v.Y ^ 2 + v.Z ^ 2) * 0.036
end

-- 记录“离目标距离 / 速度”，用来判断有没有绕圈。每类每次出击最多 90 行。
-- 注：飞行中改实例的 SpeedMaximum 不生效（飞行组件在发射时就存下了），只能在发射前改默认对象
local function follow(trace, w, log)
    local t = w.TargetToHome
    if not valid(t) then return end
    local a, b, now = w:K2_GetActorLocation(), t:K2_GetActorLocation(), os.clock()
    local dist = math.sqrt((a.X - b.X) ^ 2 + (a.Y - b.Y) ^ 2 + (a.Z - b.Z) ^ 2) / 100
    trace.min = math.min(trace.min or dist, dist)
    if trace.lines >= 90 or now - trace.last < 0.3 then return end
    trace.last, trace.lines = now, trace.lines + 1
    log("%s t=%.1f dist=%.0fm speed=%.0f target=%.0f km/h", trace.tag, now - trace.t0, dist, speedKmh(w), speedKmh(t))
end

function M.reset()
    done, sampled, samples = {}, {}, 0
    resetTraces()
end

function M.tick(cfg, pawn, log)
    local act = pawn.PlayerWeaponActivator
    if not valid(act) then return end
    local list, current, budget = act.ActiveWeapons, {}, 64
    traces.uav.seen, traces.msl.seen = false, false
    for i = 1, math.min(#list, 600) do
        local w = list[i]
        if valid(w) then
            local a = w:GetAddress()
            if isUavAt[a] == nil or not done[a] then isUavAt[a] = w:GetFullName():find("BP_plwp_4uav", 1, true) ~= nil end
            local trace = isUavAt[a] and traces.uav or traces.msl
            if trace.addr == nil and trace.lines < 90 and valid(w.TargetToHome) then trace.addr, trace.t0 = a, os.clock() end
            if a == trace.addr then
                trace.seen = true
                local okT, errT = pcall(follow, trace, w, log)
                if not okT and not traceError then traceError = true; log("ERROR trace: %s", tostring(errT)) end
            end
            if done[a] then current[a] = true
            elseif budget > 0 then
                budget = budget - 1
                current[a] = true
                local ok, fx = pcall(function() return w.FireParticles_Niagara end)
                local hasFx = ok and valid(fx)
                local setOk, err = true, nil
                if hasFx and cfg.TRAIL_SLOWMO ~= 1 then
                    setOk, err = pcall(function() fx:SetCustomTimeDilation(cfg.TRAIL_SLOWMO + 0.0) end)
                end
                local class = w:GetFullName():match("^(%S+)") or "?"
                if not sampled[class] and samples < 12 then
                    sampled[class], samples = true, samples + 1
                    local function read(k) local o, v = pcall(function() return w[k] end); return o and tostring(v) or "?" end
                    local o1, asset = pcall(function() return fx:GetAsset():GetFullName():match("([^/%.]+)$") end)
                    local o2, dil = pcall(function() return fx:GetCustomTimeDilation() end)
                    log("FIRED %s drop=%s speedMax=%s turn=%s ease=%s trailTime=%s fx=%s dilation=%s%s", class, read("InitialDropSpeed"), read("SpeedMaximum"),
                        read("MaxRotationAngle"), read("ReducedHomingRotationAngle"), read("TrailTime"), hasFx and o1 and tostring(asset) or "无",
                        hasFx and o2 and tostring(dil) or "无", setOk and "" or (" 设置失败: " .. tostring(err)))
                end
            end
        end
    end
    for _, t in pairs(traces) do
        if t.addr and not t.seen then -- 打完或收回了，下次跟踪新的一枚
            if t.min then log("%s END t=%.1f min=%.0fm", t.tag, os.clock() - t.t0, t.min) end
            t.addr, t.min = nil, nil
        end
    end
    done = current -- 只记还在飞的，对象池复用地址时会重新处理
end

return M
