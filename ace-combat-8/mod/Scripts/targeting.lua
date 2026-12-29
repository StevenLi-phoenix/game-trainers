-- 已有足够导弹在飞的目标自动让位，让下一轮齐射直接锁新目标。
-- 原版多目标锁定从“当前选中目标”起，按候选列表顺序往后排 8 个；所以只要把选中目标
-- 挪到一段没被攻击的目标开头，游戏会自己重新分配全部锁定框。本文件支持实时热更新。
local M = {}

local function valid(o)
    if o == nil then return false end
    local ok, v = pcall(function() return o:IsValid() end)
    return ok and v == true
end

-- 地址 -> 在飞导弹的总伤害
function M.inbound(act)
    local map, seen, count = {}, {}, 0
    for _, listName in ipairs({ "ActiveWeapons", "SpawnedWeapons" }) do
        local list = act[listName]
        for i = 1, math.min(#list, 600) do
            local w = list[i]
            if valid(w) then
                local a = w:GetAddress()
                if not seen[a] then
                    seen[a] = true
                    local t = w.TargetToHome
                    if valid(t) then
                        local ta = t:GetAddress()
                        map[ta] = (map[ta] or 0) + (w.Damage or 0)
                        count = count + 1
                    end
                end
            end
        end
    end
    return map, count
end

-- 在飞伤害够打死它才算“已处理”。血厚的目标会继续锁，直到够数
function M.handled(target, map, factor)
    local dmg = map[target:GetAddress()]
    if not dmg or dmg <= 0 then return false end
    local ok, hp = pcall(function() return target:GetHealth() end)
    if not ok or type(hp) ~= "number" then return true end
    return dmg * factor >= hp, hp, dmg
end

-- free[i] 表示候选 i 还没被处理。从 after 往后找，选一个起点让接下来 window 个里空闲的最多
function M.pick(free, after, window)
    local n, best, bestScore = #free, nil, 0
    for step = 1, n do
        local i = (after + step - 1) % n + 1
        if free[i] then
            local score = 0
            for k = 0, math.min(window, n) - 1 do
                if free[(i + k - 1) % n + 1] then score = score + 1 end
            end
            if score > bestScore then best, bestScore = i, score end
        end
    end
    return best, bestScore
end

-- true = 空中，false = 地面，nil = 问不出来
function M.isAir(target)
    local ok, v = pcall(function() return target:IsAir() end)
    if ok and type(v) == "boolean" then return v end
    return nil
end

local lastSwitch, logged = 0, 0
function M.tick(cfg, pawn, log)
    if not cfg.SKIP_ENGAGED_AIR and not cfg.SKIP_ENGAGED_GROUND then return end
    local now = os.clock()
    if now - lastSwitch < cfg.SKIP_INTERVAL_SEC then return end
    local act, comp = pawn.PlayerWeaponActivator, pawn.TargetSelectionComponent
    if not valid(act) or not valid(comp) then return end
    local selected = comp:GetSelectedTarget()
    if not valid(selected) then return end
    local air = M.isAir(selected)
    if air == nil then
        if logged == 0 then logged = 1; log("TARGET_KIND_UNKNOWN 问不出目标是空中还是地面，不自动跳过") end
        return
    end
    if air and not cfg.SKIP_ENGAGED_AIR or not air and not cfg.SKIP_ENGAGED_GROUND then return end
    local map, flying = M.inbound(act)
    if flying == 0 then return end
    local done, hp, dmg = M.handled(selected, map, cfg.SKIP_DAMAGE_FACTOR)
    if not done then return end

    local list, free, objs, at = comp.TargetCandidates, {}, {}, 0
    local selectedAddr = selected:GetAddress()
    for i = 1, math.min(#list, 512) do
        local t = list[i]
        if valid(t) then
            objs[#objs + 1] = t
            -- 只在同类里换：打地面时不会突然跳去锁飞机
            free[#objs] = not M.handled(t, map, cfg.SKIP_DAMAGE_FACTOR) and M.isAir(t) == air
            if t:GetAddress() == selectedAddr then at = #objs end
        end
    end
    local index, score = M.pick(free, at, cfg.MAX_TARGETS)
    if not index then return end -- 全都有导弹在飞，留在原地等
    comp:SelectTarget(true, objs[index], false)
    lastSwitch = now
    if logged < 40 then
        logged = logged + 1
        local after = comp:GetSelectedTarget()
        log("RETARGET %s flying=%d candidates=%d free8=%d hp=%s dmg=%s accepted=%s", air and "air" or "ground", flying, #objs, score, tostring(hp), tostring(dmg),
            tostring(valid(after) and after:GetAddress() == objs[index]:GetAddress()))
    end
end

return M
