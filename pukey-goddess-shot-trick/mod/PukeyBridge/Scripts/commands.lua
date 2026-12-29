local json = require("json")
local L = require("lib")
local U = require("ui")
local G = require("game")
local S = require("search")
local T = require("trace")

local C, Help = {}, {}
local function cmd(name, help, fn) C[name], Help[name] = fn, help end
local ADMIN = {}
local function admin(name, help, fn) ADMIN[name] = true cmd(name, "[调试] " .. help, fn) end

local function await(kind)
    local s = G.subs()
    local a = G.awaiting(s)
    if not a or a.kind ~= kind then error(("refused: need awaiting=%s, now %s"):format(kind, a and a.kind or "busy"), 0) end
    return a, s
end
-- 点完后界面要播收起动画，这段时间旧选项还显示着；上锁避免把它当成新的决策点
local function press(btn, lock) L.clickNav(btn) G.uiLock = os.clock() + (lock or 1.2) return "ok" end

-- ---------- 通用 ----------
cmd("help", "列出全部命令", function() local r = json.array({}) for k, v in pairs(Help) do r[#r + 1] = { name = k, help = v } end table.sort(r, function(a, b) return a.name < b.name end) return r end)
cmd("ping", "桥是否在线", function() return { pong = true, map = L.map() } end)
cmd("state", "当前局面与正在等待的决策；full=true 附全部可点按钮", function(a) return G.state(a.full) end)
cmd("ui.buttons", "列出所有可点按钮（含帮助按钮）", function() local r = json.array({}) for _, b in ipairs(U.buttons(true)) do r[#r + 1] = { name = b.name, text = b.text, window = b.window } end return r end)
cmd("ui.click", "点击按钮 name=控件名或文字 [window=窗口类名]", function(a)
    local b = U.find(a.name, a.window)
    if not b then error("no clickable button: " .. tostring(a.name), 0) end
    if b.name == "Button_DeleteSaveGame" and not a.confirm_delete_save then error("refused: deletes the save; pass confirm_delete_save=true", 0) end
    if b.name:find("Discord") or b.name:find("Twitter") or b.name:find("Issue") or b.name:find("StreamGuide") or b.name:find("QQ") then error("refused: opens an external web page", 0) end
    U.click(b) return { clicked = b.name, window = b.window }
end)
cmd("ui.text", "列出某窗口的可见文字 window=类名（缺省为全部窗口）", function(a)
    local r = {}
    for _, w in ipairs(L.live("UserWidget")) do
        if L.try(function() return w:IsInViewport() end) and L.shown(w) and (not a.window or L.class(w) == a.window) then r[L.class(w)] = U.texts(w) end
    end
    return r
end)
cmd("ui.skip", "跳过当前可跳过的影片/漫画", function()
    local sk = U.skipButton() or error("nothing skippable now", 0)
    return { skipped = sk:RequestSkip(FName("Mouse")) }
end)
cmd("next", "推进对话/提示（注入 IA_Common_Next）", function() L.inject("IA_Common_Next", 1.0) return "ok" end)
cmd("confirm", "关闭当前只有确定按钮的弹窗，返回其文字", function() local a = await("dialog") press(a.obj) return { window = a.window, text = a.text } end)
cmd("choose", "选项：index=N（列表）或 side=left|right（双手选择）", function(a)
    local s = G.subs()
    local w = G.awaiting(s)
    if w and w.kind == "choice" then
        local i = tonumber(a.index)
        if not i or not L.valid(w.list.ChoiceButtons[i]) then error("bad index", 0) end
        return press(w.list.ChoiceButtons[i])
    end
    if w and w.kind == "hand_choice" then
        if a.side ~= "left" and a.side ~= "right" then error("side=left|right", 0) end
        if not w[a.side] then error("that side is disabled", 0) end
        return press(a.side == "left" and w.obj.NavButtonLeft or w.obj.NavButtonRight)
    end
    error("refused: no choice is pending, now " .. (w and w.kind or "busy"), 0)
end)

-- ---------- 标题 ----------
cmd("title.new", "标题：新游戏（随后选难度）；已有存档时需 overwrite=true", function(a)
    local p = L.gi("BCS_PlayerProgressSubsystem")
    if p:DoesSaveDataExist() and not a.overwrite then error("refused: a save exists; new game resets run progress. pass overwrite=true", 0) end
    local b = U.find("Button_NewGame") or U.find("Button_NewGame_1") or error("no NewGame button", 0)
    U.click(b) return "ok"
end)
cmd("title.continue", "标题：继续游戏", function() U.click(U.find("Button_Continue") or error("Continue is not available", 0)) return "ok" end)
cmd("title.difficulty", "选择难度并确定 difficulty=normal|hard", function(a)
    await("difficulty")
    local d = L.first("BCS_DifficultySelectDialog")
    local want = a.difficulty == "hard" and 1 or a.difficulty == "normal" and 0 or error("difficulty=normal|hard", 0)
    if d.SelectedDifficulty ~= want then d:SelectDifficulty(want) end
    if d.SelectedDifficulty ~= want then error("difficulty was not selected", 0) end
    return press(d.YesButton)
end)

-- ---------- 对局 ----------
cmd("bottle.accept", "就用这组酒开始（领取组合奖励金币）", function() local a = await("bottles") return press(a.obj.NavButtonRight) end)
cmd("bottle.reroll", "花金币换一组酒", function() local a = await("bottles") if not a.left then error("refused: cannot reroll (not enough coins)", 0) end return press(a.obj.NavButtonLeft) end)
cmd("fam.accept", "接受魔女的规则变更", function() local a = await("fam_trick") return press(a.obj.NavButtonRight) end)
cmd("fam.reroll", "花金币让魔女换一个规则", function() local a = await("fam_trick") if not a.left then error("refused: cannot change (not enough coins)", 0) end return press(a.obj.NavButtonLeft) end)
cmd("trick.use", "使用手牌里的酒诡 index=N", function(a)
    local w, s = await("tricks")
    local hand = L.arr(s.prog:GetCurrentSkillItems())
    local item = hand[tonumber(a.index) or 0]
    if not L.valid(item) then error("bad index", 0) end
    local info = G.trick(s, item, a.index)
    if not info.faceDown and not info.usable then error(("refused: %s cannot be used now (%s)"):format(info.name, info.deny), 0) end
    for _, c in ipairs(L.live("WB_MainGame_SkillCard_C")) do
        if L.valid(c.SkillData) and c.SkillData:GetAddress() == item:GetAddress() and L.shown(c) then
            G.lastTrick = info
            T.log("trick.use", { trick = info })
            L.clickNav(c)
            return info
        end
    end
    error("card widget not found", 0)
end)
cmd("trick.cancel", "指定杯子前反悔，收回这张酒诡", function()
    await("glass_target")
    local sk = U.trickCancel() or error("refused: cannot cancel now", 0)
    return { canceled = sk:RequestSkip(FName("Mouse")) }
end)
cmd("trick.done", "不再用酒诡，进入选杯", function() local a = await("tricks") return press(a.obj.WB_ChoiseHandItem_Right) end)
cmd("discard", "手牌超上限时弃牌（每张换金币）indices=[..]", function(a)
    local w = await("discard")
    local want = type(a.indices) == "table" and a.indices or { a.indices }
    if #want ~= w.need then error(("need exactly %d cards"):format(w.need), 0) end
    local ds = w.obj.DiscardSelection
    local items = L.arr(ds.AvailableItems)
    for _, i in ipairs(want) do
        local item = items[tonumber(i) or 0]
        if not L.valid(item) then error("bad index " .. tostring(i), 0) end
        if not ds:IsSelected(item) then ds:Toggle(item) end
    end
    w.obj:RefreshDiscardVisuals()
    if not ds:CanConfirm() then error("selection is not valid", 0) end
    w.obj:ConfirmDiscard()
    return "ok"
end)
cmd("glass.pick", "选杯（从左到右 1..N）；技能需要指定杯子时也用它", function(a)
    local s = G.subs()
    local w = G.awaiting(s)
    if not w or (w.kind ~= "glass" and w.kind ~= "glass_target") then error("refused: not selecting a glass, now " .. (w and w.kind or "busy"), 0) end
    local i, ok = tonumber(a.index), false
    for _, x in ipairs(w.selectable) do if x == i then ok = true end end
    if not ok then error("refused: that glass is not selectable", 0) end
    local g
    for _, x in ipairs(w.glasses) do if x.index == i then g = x end end
    T.log("glass.pick", { index = i, purpose = w.kind, open = g.open, drink = g.drink })
    s.sel:SetSelectedActor(g.obj)
    g.obj:ReceiveActorOnClicked({ KeyName = FName("LeftMouseButton") })
    G.pickLock = os.clock() + 3.0
    return { picked = i, purpose = w.kind, drink = g.drink }
end)
cmd("coin.stop", "天堂地狱：按下停住硬币（正=水，反=地狱生命之水）", function() await("coin_spin") L.inject("IA_Common_Next", 1.0) return "ok" end)

-- ---------- 探索 ----------
cmd("search.interact", "走到物件旁并交互 spot=PaintingLeft 等", function(a)
    local s = G.subs()
    local w = G.awaiting(s)
    if not w or w.kind ~= "search" then error("refused: not in free exploration, now " .. (w and w.kind or "busy"), 0) end
    for _, o in ipairs(G.objects(s)) do if o.spot == a.spot then S.start(o.obj, o.spot) return { walking = o.spot } end end
    error("no interactable object at spot " .. tostring(a.spot), 0)
end)
cmd("search.goto", "走到地面坐标 x= y=（厘米）", function(a) S.goto_(a.x + 0.0, a.y + 0.0) return { walking = S.task.spot } end)
cmd("search.look", "原地环视一圈，之后 state 会列出看见的兔子", function() await("search") S.lookAround() return "looking" end)
cmd("search.walk", "走位进度", function() return S.status() end)
cmd("soul.accept", "付金币接受灵魂", function() local a = await("soul") if not a.right then error("refused: cannot accept (not enough coins or condition)", 0) end return press(a.obj.NavButtonRight) end)
cmd("soul.reject", "拒绝灵魂", function() local a = await("soul") return press(a.obj.NavButtonLeft) end)

-- ---------- 进程 ----------
-- 只加快演出等待；回合制判定不受影响。硬币旋转时由 main.lua 压回 1 倍
cmd("speed", "演出速度倍率 x=1..4（硬币旋转时自动恢复 1 倍）", function(a)
    local x = tonumber(a.x) or error("x=1..4", 0)
    if x < 1 or x > 4 then error("refused: x must be 1..4", 0) end
    G.speed = x + 0.0
    G.applySpeed()
    return { speed = G.speed }
end)
cmd("game.quit", "正常退出游戏进程", function() local k, pc = L.kismet("KismetSystemLibrary"), L.pc() ExecuteInGameThreadWithDelay(200, function() k:QuitGame(pc:GetWorld(), pc, 0, false) end) return "quitting" end)
cmd("console", "只允许画质/帧率类控制台变量 command=\"t.MaxFPS 30\"", function(a)
    if not a.command:match("^t%.MaxFPS%s") and not a.command:match("^sg%.%w+%s") and not a.command:match("^r%.ScreenPercentage%s") then error("refused: only t.MaxFPS / sg.* / r.ScreenPercentage", 0) end
    L.kismet("KismetSystemLibrary"):ExecuteConsoleCommand(L.pc(), a.command, L.pc()) return "ok"
end)
cmd("mod.reload", "重新加载桥（更新 Lua 后）", function() RestartCurrentMod() return "reloading" end)
admin("lua", "执行任意 Lua code=...", function(a) local f, e = load(a.code, "=lua", "t") if not f then error(e, 0) end return f() end)
admin("dump.usmap", "导出 usmap", function() DumpUSMAP(true) return "ok" end)
admin("dump.jmap", "导出 jmap", function() DumpJMAP(true) return "ok" end)
admin("dump.objects", "导出对象表", function() DumpAllObjects() return "ok" end)

return { list = C, admin = ADMIN }
