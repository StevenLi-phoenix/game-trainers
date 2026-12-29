-- 酒诡：状态读取与决策点动作。
-- 诚信边界：只返回界面上看得到的信息（没翻开的杯子不给度数；硬币不给实时正反）；动作只走 UI/输入路径，不写模型字段。
local json = require("json")
local L = require("lib")
local U = require("ui")
local G = {}

local DENY = { [0] = "ok", "invalid_item", "not_selectable", "need_more_alcohol", "fam_restriction", "trick_type_locked", "not_enough_coins", "sealed", "no_target_glass" }
local TAG = "Bacchus.MainGame.State."

function G.subs()
    return { main = L.ws("BCS_MainGameSubsystem"), prog = L.gi("BCS_PlayerProgressSubsystem"), soul = L.gi("BCS_SoulSubsystem"), search = L.ws("BCS_SearchModeSubsystem"), dlg = L.ws("BCS_DialogueSubsystem"), sel = L.ws("BCS_ActorSelectionSubsystem"), script = L.gi("/Script/ChobiScript.CBS_ScriptSubsystem") }
end
local function hasTag(s, tag)
    local d = s.main and s.main.MainGameDirector
    if not L.valid(d) then return false end
    return L.try(function() return d.AbilitySystem:HasMatchingGameplayTag({ TagName = FName(tag) }) end) == true
end
G.hasTag = hasTag

-- ---------- 数据 ----------
function G.drink(d)
    if not L.valid(d) then return nil end
    return { id = d.DrinkID, name = L.text(d.DrinkName), alcohol = d.Alcohol, final = d.FinalAlcohol ~= 0 and d.FinalAlcohol ~= d.Alcohol and d.FinalAlcohol or nil, tp = d.TP, special = d.bIsSpecial or nil, blessed = d.AppliedBlessingCount > 0 and d.AppliedBlessingCount or nil }
end
local function skillDesc(item, rank)
    return L.try(function()
        local t
        item.SkillDataMap:ForEach(function(_, v)
            v:get().RankDataMap:ForEach(function(rk, rv)
                if rk:get() == rank or t == nil then t = L.text(rv:get().SkillDescriptionMain) end
            end)
        end)
        return t
    end)
end
function G.trick(s, item, i)
    if not L.valid(item) then return nil end
    if item.bIsFaceDown then return { index = i, faceDown = true } end
    local id = item.SkillItemID
    local rank = L.try(function() return s.prog:GetSkillRank(id) end) or 0
    local o = {}
    local ok = L.try(function() return s.main:CanUseTrick(item, o) end)
    return { index = i, id = id, name = L.text(item.ItemName), level = rank + 1, usable = ok == true, deny = ok ~= true and (DENY[o.OutReason or 0] or o.OutReason) or nil, sealed = item.bIsSealed or nil,
        desc = skillDesc(item, rank), remainTurns = item.AutoRemoveRemainTurn >= 0 and item.AutoRemoveRemainTurn or nil }
end
function G.famTrick(f)
    if not L.valid(f) then return nil end
    return { id = f.SkillItemID, name = L.text(f.ItemName), desc = skillDesc(f, 0) }
end
function G.drinker(d)
    if not L.valid(d) then return nil end
    local st = d.DrinkerStatus
    return { alcohol = st.AlcoholCurrent, max = st.AlcoholMax, busted = st.bBusted or nil }
end
-- 杯子按界面左→右编号；没翻开的只说"未知"
function G.glasses(s)
    local out = json.array({})
    local h = s.main and s.main.GlassPlacementHandler
    if not L.valid(h) then return out end
    local list = {}
    for i = 1, #h.GlassesOnBoard do
        local g = h.GlassesOnBoard[i]
        -- 选走的杯子会隐藏，但仍占编号
        if L.valid(g) and (not g.bHidden or L.valid(g.SelectedBy)) then list[#list + 1] = { g = g, i = L.try(function() return h:GetDisplayIndex(g) end) or i } end
    end
    table.sort(list, function(a, b) return a.i < b.i end)
    for i, x in ipairs(list) do
        local g = x.g
        local e = { index = i, obj = g, open = g.bIsOpenedToPlayer, takenBy = L.valid(g.SelectedBy) and (L.class(g.SelectedBy):find("Player") and "player" or "fam") or nil }
        if g.bIsOpenedToPlayer then
            e.drink = G.drink(g.DrinkData)
            local m = L.try(function() return g.EffectToDrink.Multiplier end)
            if m and m ~= 1 then e.multiplier = m end
        end
        if L.try(function() return g:HasGlassLabel() end) then e.label = L.text(g.GlassLabel) end
        out[#out + 1] = e
    end
    return out
end
local function strip(list) for _, x in ipairs(list) do x.obj = nil end return list end

-- 桌上几杯的构成：开瓶时已公示，只是洗杯后不知道位置。按度数排序返回，不带位置，桥重载后也能恢复。
function G.table(s)
    local h, out = s.main and s.main.GlassPlacementHandler, json.array({})
    if not L.valid(h) then return nil end
    for i = 1, #h.GlassesOnBoard do
        local g = h.GlassesOnBoard[i]
        if L.valid(g) and L.valid(g.DrinkData) then out[#out + 1] = G.drink(g.DrinkData) end
    end
    if #out == 0 then return nil end
    table.sort(out, function(a, b) if a.alcohol ~= b.alcohol then return a.alcohol < b.alcohol end return a.id < b.id end)
    return out
end
function G.board(s)
    for _, b in ipairs(FindAllOf("BP_DrinkBoard_C") or {}) do
        if L.valid(b) then
            local r = L.arr(b["Drink Options"], function(d) return G.drink(d) end)
            if #r > 0 then return r end
        end
    end
end

-- ---------- 当前在等什么 ----------
local function handChoice(s)
    local w = L.first("BCS_HandChoiceWidget")
    if not w then return nil end
    local l, r = L.clickable(w.NavButtonLeft), L.clickable(w.NavButtonRight)
    if not (l or r) or U.locked(w) then return nil end
    local function side(on, text, cost) if on then return { text = L.text(text), cost = cost } end end
    local useL = L.try(function() return w.UseMoney end)
    local useR = L.try(function() return w.UseMoneyRight end)
    return w, { left = side(l, w.Text_Left, useL and w.UseMoneyCount or nil), right = side(r, w.Text_Right, useR and w.UseMoneyCountRight or nil),
        leftDisabled = not l and L.text(w.Text_Left) or nil, rightDisabled = not r and L.text(w.Text_Right) or nil }
end
local function handCards()
    for _, w in ipairs(L.live("BCS_HandCardsWidget")) do
        if L.shown(w) and not L.class(w):find("HandCheck") then return w end
    end
end

function G.awaiting(s)
    if G.uiLock and os.clock() < G.uiLock then return nil end
    if L.map() == "Boot" then
        local b = L.first("BCS_BootNoticeWidget")
        if b then
            local sk = b.SkipButton
            if L.valid(sk) and L.try(function() return sk:IsSkipAvailable() end) then return { kind = "logo", how = "ui.skip" } end
            return { kind = "anykey", how = "客户端向窗口投递空格键（pukey boot 自动处理）" }
        end
    end
    -- 弹窗类优先（盖在最上层）
    for _, c in ipairs({ "BCS_TutorialDialogWidget", "BCS_FamTrickHelpDialogWidget", "BCS_SoulTrickHelpDialogWidget", "BCS_ItemGetWidget", "BCS_SoulResultWidget", "BCS_SoulTrickResultWidget", "BCS_TipsListWidget" }) do
        local w = L.first(c)
        if w and not U.locked(w) then
            local btn = L.try(function() return w.OkButton end)
            if not L.valid(btn) then btn = L.try(function() return w.BackButton end) end
            if L.valid(btn) and L.clickable(btn) then return { kind = "dialog", window = L.class(w), text = U.texts(w), how = "confirm", obj = btn } end
        end
    end
    local d = L.first("BCS_DifficultySelectDialog")
    if d then return { kind = "difficulty", selected = d.SelectedDifficulty == 0 and "normal" or "hard", text = U.texts(d), how = "title.difficulty difficulty=normal|hard" } end
    d = L.first("BCS_SettingConfirmDialog")
    -- 重开时序章剧本 CS_EVENT_000_00 会先问"是否跳过过场，直到首场对决"，与跳漫画的确认同样处理
    local intro = false
    if d and s.script then for _, n in ipairs(L.arr(s.script:GetRunningInstances(), function(i) return L.name(i:GetSourceAsset()) end)) do if n == "CS_EVENT_000_00" then intro = true end end end
    if d and L.clickable(d.YesButton) and (intro or L.first("BCS_ComicEventWidget")) then return { kind = "skip_confirm", text = U.texts(d), how = "ui.click name=YesButton（确认跳过漫画）|NoButton" } end
    if d and L.clickable(d.YesButton) then return { kind = "confirm", text = U.texts(d), how = "ui.click name=YesButton|NoButton" } end
    d = L.first("BCS_ChoiceListWidget")
    if d and #d.ChoiceButtons > 0 and not U.locked(d) then
        return { kind = "choice", options = L.arr(d.ChoiceButtons, function(b, i) return { index = i, text = L.widgetText(b) ~= "" and L.widgetText(b) or table.concat(U.texts(b), " ") } end), how = "choose index=N", list = d }
    end
    if L.first("WB_CoinFlip_C") then return { kind = "coin_spin", how = "coin.stop（按下瞬间决定正反；桥不提供实时正反面）" } end
    if L.map() == "Boot" and L.first("WB_Title_C") and U.find("Button_NewGame", "WB_Title_C") and not (s.script and s.script:IsAnyScriptRunning()) then return { kind = "title", how = "title.new | title.continue", canContinue = U.find("Button_Continue") ~= nil } end
    local w, c = handChoice(s)
    if w then
        c.obj = w
        if hasTag(s, TAG .. "PlayDrinkToBoard") then
            c.kind, c.how = "bottles", "bottle.accept | bottle.reroll"
            c.drinks = G.board(s)
            local o = {}
            L.try(function() s.main:CalcDrinkDeckBonus(o, o, o, o) end)
            c.bonusCoins = o.OutBonusResult
        elseif hasTag(s, TAG .. "SuggestChangeRules") then
            c.kind, c.how = "fam_trick", "fam.accept | fam.reroll"
            c.suggested = G.famTrick(s.main.LastSuggestedFamSkill)
            c.partner = G.famTrick(s.main.LastSuggestedFamSkillPartner)
        elseif s.search and s.search:IsInGamePhase() and L.valid(s.search.CurrentInteractingObject) then
            local ob = s.search.CurrentInteractingObject
            c.kind, c.how = "soul", "soul.accept | soul.reject"
            c.soul = G.soul(s, ob)
            G.seen[G.SPOT[ob.InteractPointID] or ""] = true
        else c.kind, c.how = "hand_choice", "choose side=left|right" end
        return c
    end
    local hw = handCards()
    if hw and hw.bDiscardMode and L.valid(hw.DiscardSelection) then
        local ds = hw.DiscardSelection
        return { kind = "discard", need = ds:GetRequiredCount(), selected = ds:GetSelectedCount(), cards = L.arr(ds.AvailableItems, function(x, i) return G.trick(s, x, i) end), coinPerCard = L.try(function() return s.main.MainGameRule.HandDiscardCoinPerCard end), how = "discard indices=[..]", obj = hw }
    end
    -- 选杯：技能指定杯子与自己喝的杯子共用同一个标签，用 WaitSelectForSkill 区分
    -- 刚点完杯子到下一阶段开始之间，游戏仍允许点别的杯子，这里视为已选定（进入新阶段或超时后解除）
    if G.pickLock and os.clock() < G.pickLock then return nil end
    if (hasTag(s, TAG .. "PlayerSelectGlass") or (s.main and s.main.bIsEventScene)) and s.sel and s.sel:IsSelectionEnabled() then
        local gl = G.glasses(s)
        local can, skill = json.array({}), false
        for _, g in ipairs(gl) do
            local a = g.obj
            if L.try(function() return a:CanSelect() end) and not g.takenBy then
                if a.WaitSelectForSkill then skill = true end
                can[#can + 1] = g.index
            end
        end
        if skill then
            can = json.array({})
            local onlyClosed = false
            for _, g in ipairs(gl) do if g.obj.WaitSelectForSkill then can[#can + 1] = g.index end end
        end
        if #can > 0 then
            return { kind = skill and "glass_target" or "glass", selectable = can, glasses = gl, tableDrinks = G.table(s), how = skill and "glass.pick index=N | trick.cancel" or "glass.pick index=N", trick = skill and G.lastTrick or nil, canCancel = skill and U.trickCancel() ~= nil or nil }
        end
    end
    if hw and hasTag(s, TAG .. "SelectTrickCard") and not U.locked(hw) and L.clickable(hw.WB_ChoiseHandItem_Right) then
        return { kind = "tricks", how = "trick.use index=N | trick.done", obj = hw }
    end
    local sk = U.skipButton()
    if sk then return { kind = "skippable", how = "ui.skip", obj = sk } end
    if s.dlg and L.try(function() return s.dlg:IsWaitingForNext() end) then return { kind = "next", how = "next" } end
    if s.search and s.search:IsInGamePhase() then
        local p = s.search.SearchModePlayer
        local char = L.try(function() return p:Get() end) or p
        if L.valid(char) and not L.try(function() return L.pc():IsMoveInputIgnored() end) then
            if s.search.bIsEventScene then return { kind = "walk", how = "search.goto x=0 y=0（序章：走到高脚凳）" } end
            return { kind = "search", how = "search.interact spot=NAME（自动走过去）" }
        end
    end
    return nil
end

-- ---------- 探索 ----------
local SPOT = { [0] = "None", "BarEntrance", "BackRoomDoor", "Gramophone", "GramophoneBox", "BookPile", "WallMirror", "PaintingRight", "PaintingLeft", "Armor", "CounterShelf", "FamWallet", "ToiletMirror", "Stool", "DoorToToilet", "DoorToBar", "KeyItemSpot00", "KeyItemSpot01", "SpecialPoint00", "ToiletPainting", "RabbitBarTable", "RabbitBox", "RabbitFamRoomSide", "RabbitUnderFamTable", "RabbitToilet", "RabbitTreasureBox", "FamRoomDoorInside", "FamRoomDocuments", "RabbitFamRoomChair", "FamRoomMemo", "RabbitArmorStool", "BarPainting", "FamRoomPainting" }
G.SPOT = SPOT
function G.soul(s, ob)
    local id = L.try(function() return ob.InteractPointData.SoulID end)
    if not id or id:ToString() == "None" then return nil end
    local so = L.try(function() return s.soul:FindSoulByID(id) end)
    if not L.valid(so) then return { id = id:ToString() } end
    return { id = id:ToString(), name = L.text(so.SoulName), main = L.text(so.DescriptionMain), sub = L.text(so.DescriptionSub), cost = L.try(function() return s.soul:GetEffectiveRequiredCoin(so) end) }
end
-- 灵魂名称/效果要互动过才知道（游戏里远处只看得到发光轮廓）；兔子要进过视野才列出。G.seen 在每次进入探索时清空。
G.seen = {}
local function area(p) return p.Z < -200 and "toilet" or (p.X < -240 and p.Y < -300) and "famroom" or "bar" end
function G.look(s)
    if not (s.search and s.search:IsInGamePhase()) then G.seen = {} return end
    for _, o in ipairs(FindAllOf("BCS_InteractObject_Rabbit") or {}) do
        if L.valid(o) and not o.bHidden and L.try(function() return o:WasRecentlyRendered(0.2) end) then G.seen[SPOT[o.InteractPointID]] = true end
    end
end
function G.objects(s)
    local out, seen = json.array({}), {}
    local ch = s.search and s.search.SearchModePlayer
    ch = L.valid(ch) and ch or L.try(function() return ch:Get() end)
    if not L.valid(ch) then return out end
    local me = ch:K2_GetActorLocation()
    for _, o in ipairs(FindAllOf("BCS_InteractObject") or {}) do
        if L.valid(o) and not o.bHidden and not seen[o:GetAddress()] and L.try(function() return o:GetActorEnableCollision() end) then
            seen[o:GetAddress()] = true
            local spot, p = SPOT[o.InteractPointID] or tostring(o.InteractPointID), o:K2_GetActorLocation()
            local rabbit = L.class(o):find("Rabbit") ~= nil
            if area(p) == area(me) and (not rabbit or G.seen[spot]) and L.try(function() return o:CanAcceptInteractInput() end) then
                local e = { obj = o, spot = spot, action = L.text(L.try(function() return o:GetInteractActionText() end)), text = L.text(o.FocusingText), rabbit = rabbit or nil,
                    dist = math.floor(math.sqrt((p.X - me.X) ^ 2 + (p.Y - me.Y) ^ 2)) }
                local so = G.soul(s, o)
                if so then e.hasSoul = true if G.seen[spot] then e.soul = so end end
                out[#out + 1] = e
            end
        end
    end
    return out
end

-- 演出倍率。换关卡后引擎会重置，由 main.lua 定期重新套用。走位（高倍速下一步会迈过路点）和硬币旋转时固定 1 倍
G.speed = 1.0
function G.applySpeed()
    local gs, pc = L.kismet("GameplayStatics"), L.pc()
    if not pc then return end
    local want = (G.walking or L.first("WB_CoinFlip_C")) and 1.0 or G.speed
    if math.abs(gs:GetGlobalTimeDilation(pc) - want) > 0.01 then gs:SetGlobalTimeDilation(pc, want) end
end

-- ---------- 总状态 ----------
function G.state(full)
    local s = G.subs()
    local r = { map = L.map(), windows = U.windows() }
    local a = G.awaiting(s)
    if a then
        a.obj, a.list = nil, nil
        if a.glasses then strip(a.glasses) end
    end
    r.awaiting = a or { kind = "busy" }
    r.state = s.main and s.main:IsInGamePhase() and G.stateName or nil
    if s.script then r.scripts = L.arr(s.script:GetRunningInstances(), function(i) return L.name(i:GetSourceAsset()) end) end
    if s.dlg then
        local t = L.text(s.dlg.CurrentDialogueText)
        if t and t ~= "" and s.dlg:IsDialogueVisible() then r.dialogue = t end
    end
    local p = s.prog
    if p and r.map ~= "Boot" then
        r.run = { level = p:GetCurrentGameLevel(), levelWins = p:GetCurrentLevelWinCount(), round = p:GetCurrentRoundIndex(), clearedRound = p:GetClearedRoundIndex(), coins = p:GetCoin(), lp = p:GetLP(), maxLP = p:GetMaxLP(), playerLevel = p:GetPlayerLevel(), xpToNext = p:GetXPToNextLevel(),
            difficulty = p:GetDifficulty() == 0 and "normal" or "hard", challenge = p:IsInChallengeMode() or nil, handLimit = p:GetHandLimit(), alcoholMax = p:GetAlcoholMax() }
        if s.soul then
            r.run.keyItems = L.arr(s.soul:GetOwnedKeyItems(), function(k) return L.text(k.KeyItemName) end)
            local souls = {}
            s.soul.AcquiredSoulCounts:ForEach(function(k, v) souls[k:get():ToString()] = v:get() end)
            r.run.souls = souls
        end
        r.run.unlockedDrinks = L.arr(p:GetUnlockedDrinks(), function(d) return L.text(d.DrinkName) end)
        r.run.endings = L.arr(p:GetAchievedEndingIDs())
    end
    local m = s.main
    if m and m:IsInGamePhase() then
        r.battle = { turn = m.CurrentTurn, player = G.drinker(m.Player), fam = G.drinker(m.Bartender), famTricks = L.arr(m:GetCurrentFamSkills(), G.famTrick), famGauge = m:GetFamRuleGauge() .. "/" .. m:GetFamRuleGaugeMax(),
            hand = L.arr(p:GetCurrentSkillItems(), function(x, i) return G.trick(s, x, i) end), trickCoinCost = m:GetTrickUseCoinCost() ~= 0 and m:GetTrickUseCoinCost() or nil, tableDrinks = G.table(s),
            glasses = not (a and a.glasses) and strip(G.glasses(s)) or nil }
    end
    if s.search and s.search:IsInGamePhase() then
        r.search = { won = s.search.bIsWon, remaining = s.search.CurrentCanSearchCount, max = s.search.MaxSearchCount, objects = strip(G.objects(s)) }
    end
    if full or r.awaiting.kind == "busy" or r.awaiting.kind == "logo" then
        r.buttons = json.array({})
        for _, b in ipairs(U.buttons(full)) do r.buttons[#r.buttons + 1] = { name = b.name, text = b.text ~= "" and b.text or nil, window = b.window } end
    end
    return r
end
return G
