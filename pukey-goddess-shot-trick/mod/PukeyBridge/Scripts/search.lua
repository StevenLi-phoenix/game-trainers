-- 探索阶段的自动走位：注入 IA_Move、转动视角，走到能触发"聚焦"的位置后注入 IA_Interact。不瞬移。
local L = require("lib")
local G = require("game")
local T = require("trace")
local N = require("nav")
local S = { task = nil }

local function char(s)
    local p = s.search and s.search.SearchModePlayer
    if p == nil then return nil end
    if L.valid(p) then return p end
    local c = L.try(function() return p:Get() end) or L.try(function() return p:get() end)
    if L.valid(c) then return c end
    for _, x in ipairs(FindAllOf("BCS_SearchModeCharacter") or {}) do if L.valid(x) and L.valid(x.Controller) then return x end end
end
S.char = char
local function atan2(y, x) return math.deg(math.atan(y, x)) end
-- 注意：FRotator 的俯仰字段在反射里叫小写 pitch，写成 Pitch 会被静默忽略
-- 瞄准点：兔子用它的交互盒中心，其余用 Actor 位置
local function center(o)
    local b = L.try(function() return o.InteractBox end)
    if L.valid(b) then return b:K2_GetComponentLocation() end
    return o:K2_GetActorLocation()
end
-- 游戏的瞄准是从角色位置 +80 射出的 100cm、半径 5cm 的射线，要正中碰撞盒；到位后按这张表小幅扫角度
local SWEEP = { { 0, 0 }, { -6, 0 }, { 6, 0 }, { 0, -8 }, { 0, 8 }, { -12, 0 }, { 12, 0 }, { -6, -8 }, { -6, 8 }, { 6, -8 }, { 6, 8 }, { -20, 0 }, { 20, 0 }, { 0, -16 }, { 0, 16 }, { -12, -12 }, { -12, 12 }, { -28, 0 } }
S.center = center

function S.start(target, spot)
    S.task = { target = target, spot = spot, frames = 0, last = nil, stuck = 0, side = 1, phase = "walk" }
end
function S.goto_(x, y)
    S.task = { point = { X = x, Y = y }, spot = ("(%d,%d)"):format(math.floor(x), math.floor(y)), frames = 0, stuck = 0, side = 1, phase = "walk" }
end
-- 原地转一圈看看四周（兔子这类东西进过视野才会列出来）
function S.lookAround() S.task = { look = 0, spot = "look", frames = 0, phase = "walk", yaw = L.pc():GetControlRotation().Yaw } end
function S.status()
    local t = S.task
    return t and { spot = t.spot, phase = t.phase, frames = t.frames, error = t.error, dist = t.dist } or { phase = "idle" }
end
local function finish(phase, err)
    S.task.phase, S.task.error = phase, err
    T.log("search.walk", { spot = S.task.spot, phase = phase, error = err, frames = S.task.frames })
end

function S.tick()
    local t = S.task
    local busy = t ~= nil and t.phase ~= "done" and t.phase ~= "failed"
    if G.walking ~= busy then G.walking = busy G.applySpeed() end
    if not busy then return end
    t.frames = t.frames + 1
    if t.frames > 1200 then return finish("failed", "timeout walking to target") end
    if t.look then
        t.look = t.look + 6
        L.pc():SetControlRotation({ pitch = -8.0, Yaw = t.yaw + t.look, Roll = 0.0 })
        if t.look >= 360 then finish("done") end
        return
    end
    local s = G.subs()
    local c, pc = char(s), L.pc()
    if not c or not (t.point or L.valid(t.target)) then return finish("failed", "no search character or target is gone") end
    if L.try(function() return pc:IsMoveInputIgnored() end) then
        if t.phase == "interact" or t.point then return finish("done") end
        return finish("failed", "player control was taken away")
    end
    local me = c:K2_GetActorLocation()
    local to = t.point and { X = t.point.X, Y = t.point.Y, Z = me.Z + 60 } or center(t.target)
    local eye = me.Z + 60
    local dx, dy = to.X - me.X, to.Y - me.Y
    local dist = math.sqrt(dx * dx + dy * dy)
    t.dist = math.floor(dist)
    local yaw = atan2(dy, dx)
    pc:SetControlRotation({ pitch = math.max(-60, math.min(60, atan2(to.Z - eye, math.max(dist, 1)))), Yaw = yaw, Roll = 0.0 })
    if t.point and dist < 40 then return finish("done") end
    if t.target and t.target.bIsFocused then
        if t.phase ~= "interact" then t.phase, t.wait = "interact", 0 end
        t.wait = t.wait + 1
        if t.wait == 4 then L.inject("IA_Interact", 1.0) end
        if t.wait > 10 then return finish("done") end
        return
    end
    -- 沿路点走；走不动就从当前位置重新寻路，累计 4 次放弃
    if not t.path then
        t.path, t.goalDist = N.path(c, to)
        t.wp, t.last, t.lastFrame = 1, me, t.frames
        t.tries = (t.tries or 0) + 1
        if t.tries > 4 then return finish("failed", ("cannot reach target, closest %.0fcm"):format(t.goalDist)) end
    end
    if t.frames - t.lastFrame >= 20 then
        if math.sqrt((me.X - t.last.X) ^ 2 + (me.Y - t.last.Y) ^ 2) < 8 and t.wp <= #t.path then t.path = nil return end
        t.last, t.lastFrame = me, t.frames
    end
    local w = t.path[t.wp]
    while w and math.sqrt((w.X - me.X) ^ 2 + (w.Y - me.Y) ^ 2) < 22 do t.wp = t.wp + 1 w = t.path[t.wp] end
    if w then
        pc:SetControlRotation({ pitch = 0.0, Yaw = atan2(w.Y - me.Y, w.X - me.X), Roll = 0.0 })
        L.inject("IA_Move", 0.0, 1.0)
        t.arrived = nil
    else
        -- 到了最近点：面向目标，小步靠近，等游戏自己的瞄准系统聚焦
        if t.point then return finish("done") end
        t.arrived = (t.arrived or 0) + 1
        local ox, oy, oz = to.X - me.X, to.Y - me.Y, to.Z - (me.Z + 80)
        local w2 = SWEEP[(t.arrived // 5) % #SWEEP + 1]
        pc:SetControlRotation({ pitch = math.max(-80, math.min(80, atan2(oz, math.max(1, math.sqrt(ox * ox + oy * oy))) + w2[1])), Yaw = atan2(oy, ox) + w2[2], Roll = 0.0 })
        if t.arrived < 15 and t.arrived % 3 == 0 then L.inject("IA_Move", 0.0, 0.6) end
        if t.arrived > 5 * #SWEEP then t.path, t.arrived = nil, nil end
    end
end
return S
