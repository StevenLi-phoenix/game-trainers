-- 与 UE 对象打交道的公共函数。约定：取不到就返回 nil，不抛错。
local json = require("json")
local L = {}

function L.valid(o)
    if type(o) ~= "userdata" then return false end
    local ok, v = pcall(function() return o:IsValid() end)
    return ok and v
end
function L.try(f, ...) local ok, v = pcall(f, ...) if ok then return v end end
function L.name(o) return L.valid(o) and o:GetFName():ToString() or nil end
function L.class(o) return L.valid(o) and o:GetClass():GetFName():ToString() or nil end
-- 资产短名：DA_Drink_0010；运行时复制出来的实例没有规律名字，用 ID 字段识别
function L.text(t)
    if t == nil then return nil end
    local s = L.try(function() return t:ToString() end)
    if s == nil then return nil end
    s = s:gsub("\r", ""):gsub("<[^<>]->", "")
    return s
end
function L.enum(v, names) return names[v] or v end

local function cdo(path) local o = StaticFindObject(path) return L.valid(o) and o or nil end
function L.kismet(n) return cdo("/Script/Engine.Default__" .. n) end

function L.pc()
    for _, c in ipairs(FindAllOf("PlayerController") or {}) do
        if L.valid(c) and L.valid(c.Player) then return c end
    end
end
function L.map()
    local pc = L.pc()
    if not pc then return nil end
    local w = pc:GetWorld()
    return L.valid(w) and L.name(w) or nil
end
local function sub(fn, cls)
    local pc, lib, c = L.pc(), L.kismet("SubsystemBlueprintLibrary"), StaticFindObject(cls:find("/") and cls or "/Script/Bacchus." .. cls)
    if not (pc and lib and L.valid(c)) then return nil end
    local s = L.try(function() return lib[fn](lib, pc, c) end)
    return L.valid(s) and s or nil
end
function L.ws(cls) return sub("GetWorldSubsystem", cls) end
function L.gi(cls) return sub("GetGameInstanceSubsystem", cls) end

function L.arr(a, f)
    local out = json.array({})
    if a == nil then return out end
    L.try(function()
        for i = 1, #a do
            local v = a[i]
            if type(v) == "userdata" and v.get and v.type and v:type() ~= nil and v:type():find("Param") then v = v:get() end
            local r = f and f(v, i) or v
            if r ~= nil then out[#out + 1] = r end
        end
    end)
    return out
end

-- ---------- 界面 ----------
-- 所属的 UserWidget（WidgetTree 的外层）
function L.owner(w)
    local o = w:GetOuter()
    if L.valid(o) and L.class(o) == "WidgetTree" then o = o:GetOuter() end
    return L.valid(o) and o or nil
end
-- 有效可见：自己和全部祖先都没有 Collapsed/Hidden、不透明度大于 0，且最外层在视口里
function L.shown(w, clickable)
    local cur, guard = w, 0
    while L.valid(cur) and guard < 60 do
        guard = guard + 1
        local v = L.try(function() return cur:GetVisibility() end)
        if v == 1 or v == 2 then return false end
        if clickable and v == 3 then return false end
        if (L.try(function() return cur:GetRenderOpacity() end) or 1) <= 0.01 then return false end
        if clickable and L.try(function() return cur:GetIsEnabled() end) == false then return false end
        local p = L.try(function() return cur:GetParent() end)
        if L.valid(p) then cur = p
        else
            if L.try(function() return cur:IsInViewport() end) then return true, cur end
            local o = L.owner(cur)
            if not o then return false end
            local cls = L.class(o)
            if cls == "GameInstance" or cls == "WidgetComponent" then return false end
            cur = o
        end
    end
    return false
end
function L.live(cls)
    local out = {}
    for _, w in ipairs(FindAllOf(cls) or {}) do
        if L.valid(w) and w:GetFullName():find("/Engine/Transient", 1, true) then out[#out + 1] = w end
    end
    return out
end
function L.first(cls)
    for _, w in ipairs(L.live(cls)) do if L.shown(w) then return w end end
end
-- 组件自身和内部 TextBlock 的可见文字
function L.widgetText(w)
    local parts, seen = {}, {}
    local function add(s) if s and s ~= "" and s ~= "Button Text" and not seen[s] then seen[s] = true parts[#parts + 1] = s end end
    add(L.try(function() return L.text(w.ComponentText) end))
    return table.concat(parts, " / ")
end

-- 能不能点：从内部 Button 往上判定
function L.clickable(c)
    local b = L.try(function() return c.NavButton end)
    return L.shown(L.valid(b) and b or c, true)
end
-- 帧调度：由 main.lua 的主循环驱动。（在循环回调里嵌套注册 ExecuteInGameThreadAfterFrames 会丢失，不能用）
local queue = {}
function L.later(frames, fn) queue[#queue + 1] = { n = frames, fn = fn } end
function L.runQueue(onError)
    local due, rest = {}, {}
    for _, x in ipairs(queue) do
        x.n = x.n - 1
        if x.n <= 0 then due[#due + 1] = x else rest[#rest + 1] = x end
    end
    queue = rest
    for _, x in ipairs(due) do local ok, e = pcall(x.fn) if not ok and onError then onError(e) end end
end
-- 真实点击路径。UButton 的按下事件有两类监听者：导航插件的 UINavComponent 处理函数、蓝图里直接绑在 Button 上的 BndEvt 函数，
-- 两类都要触发。有些控件要求悬停后隔一帧才算聚焦，所以先悬停，4 帧后在同一帧内完成 按下→松开→点击。
local function bound(c, b, ev)
    for _, x in ipairs(L.try(function() return b[ev]:GetBindings() end) or {}) do
        local fn = L.try(function() return x.FunctionName:ToString() end)
        if fn and fn:find("^BndEvt__") and L.valid(x.Object) then x.Object[fn](x.Object) end
    end
end
function L.clickNav(c)
    local b = c.NavButton
    if not L.valid(b) then error("button has no NavButton", 0) end
    c:OnButtonHovered()
    L.later(4, function()
        if not L.valid(c) then return end
        c:OnButtonHovered()
        c:OnButtonPressed()
        if L.valid(b) then bound(c, b, "OnPressed") end
        if L.valid(c) then c:OnButtonReleased() end
        if L.valid(c) then c:OnButtonClicked() if L.valid(b) then bound(c, b, "OnClicked") end end
    end)
end

-- ---------- 输入注入（Enhanced Input，与键盘/手柄走同一条路径） ----------
local IA = "/Game/Bacchus/Gameplay/Input/%s.%s"
function L.inject(action, x, y)
    local pc = L.pc()
    local lib = L.kismet("SubsystemBlueprintLibrary")
    local cls = StaticFindObject("/Script/EnhancedInput.EnhancedInputLocalPlayerSubsystem")
    local ia = StaticFindObject(IA:format(action, action))
    if not L.valid(ia) then error("input action not loaded: " .. action, 0) end
    local s = lib:GetLocalPlayerSubSystemFromPlayerController(pc, cls)
    if not L.valid(s) then error("no EnhancedInput subsystem", 0) end
    s:InjectInputVectorForAction(ia, { X = x or 1.0, Y = y or 0.0, Z = 0.0 }, {}, {})
end
return L
