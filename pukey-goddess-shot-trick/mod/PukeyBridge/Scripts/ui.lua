-- 通用界面层：枚举可点按钮、点击、对话推进。所有动作都走游戏自己的 UI 处理函数。
local json = require("json")
local L = require("lib")
local U = {}

-- 只供人看的帮助按钮，不进选项列表
local function isHelp(n) return n:find("Help") or n:find("StatusCheck") or n:find("HandCheck") or n:find("SoulTrickNav") end

function U.buttons(all)
    local out = {}
    for _, c in ipairs(L.live("UINavComponent")) do
        if L.clickable(c) then
            local n, o = L.name(c), L.owner(c)
            -- 往上找到最外层窗口，便于区分同名按钮
            local top = o
            while top and not L.try(function() return top:IsInViewport() end) do local x = L.owner(top) if not x then break end top = x end
            if all or not isHelp(n) then
                out[#out + 1] = { obj = c, name = n, text = L.widgetText(c), window = L.class(top) }
            end
        end
    end
    table.sort(out, function(a, b) return (a.window or "") .. a.name < (b.window or "") .. b.name end)
    return out
end
function U.find(name, window)
    for _, b in ipairs(U.buttons(true)) do
        if (b.name == name or b.text == name) and (not window or b.window == window) then return b end
    end
end
function U.locked(w) return L.try(function() return w:IsMenuInputLocked() end) == true end
function U.click(b)
    local top = L.try(function() return b.obj.ParentWidget end)
    if L.valid(top) and U.locked(top) then error("menu input is locked for a moment, retry", 0) end
    L.clickNav(b.obj)
end

function U.windows()
    local out = json.array({})
    for _, w in ipairs(L.live("UserWidget")) do
        if L.try(function() return w:IsInViewport() end) and L.shown(w) then out[#out + 1] = L.class(w) end
    end
    return out
end
-- 可跳过的影片/漫画按钮。"取消使用酒诡"按钮是同一个类（InputMode=Back），必须排除
function U.skipButton()
    for _, sk in ipairs(L.live("BCS_SkipButton")) do
        if sk.InputMode == 0 and L.shown(sk) and L.try(function() return sk:IsSkipAvailable() end) then return sk end
    end
end
function U.trickCancel()
    for _, sk in ipairs(L.live("BCS_SkipButton")) do
        if sk.InputMode == 1 and L.shown(sk) and L.try(function() return sk:IsSkipAvailable() end) then return sk end
    end
end
-- 某个窗口里全部可见的 TextBlock 文字（按树顺序）
function U.texts(w)
    local out, me = json.array({}), w:GetFullName():match("^%S+ (.*)$")
    for _, t in ipairs(L.live("TextBlock")) do
        if t:GetFullName():find(me, 1, true) and L.shown(t) then
            local s = L.text(L.try(function() return t:GetText() end))
            if s and s ~= "" then out[#out + 1] = s end
        end
    end
    return out
end
return U
