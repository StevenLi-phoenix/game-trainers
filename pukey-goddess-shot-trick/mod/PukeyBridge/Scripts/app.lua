-- 桥的主体：命令执行、trace、每帧循环。由 main.lua 加载。
-- 传输：文件信箱。客户端写 ipc/req.json（先写 .tmp 再改名），桥在游戏线程每帧检查一次，结果写 ipc/res-<id>.json。
local json = require("json")
local L = require("lib")
local T = require("trace")
local G = require("game")
local S = require("search")
local Commands = require("commands")

local DIR = debug.getinfo(1, "S").source:match("^@(.*)[/\\]Scripts[/\\]")
local function log(fmt, ...) print(string.format("[PukeyBridge] " .. fmt .. "\n", ...)) end
T.open(DIR)

local QUIET = { ping = true, state = true, help = true, ["search.walk"] = true, ["ui.buttons"] = true, ["ui.text"] = true }
local function exists(p) local f = io.open(p, "rb") if f then f:close() return true end return false end

local function run(req)
    local fn = Commands.list[req.cmd]
    if not fn then return { id = req.id, ok = false, error = "unknown command: " .. tostring(req.cmd) } end
    if Commands.admin[req.cmd] then
        if not exists(DIR .. "/admin.flag") then return { id = req.id, ok = false, error = "refused: admin command (create admin.flag in the mod folder to enable debugging)" } end
        T.log("admin", { cmd = req.cmd, code = req.args and req.args.code })
    end
    local good, r = xpcall(fn, function(e) return type(e) == "string" and not e:find("^%S+%.lua:%d+") and e or debug.traceback(tostring(e), 2) end, req.args or {})
    if not QUIET[req.cmd] and not Commands.admin[req.cmd] then T.log("cmd", { cmd = req.cmd, args = req.args, ok = good, error = not good and r or nil }) end
    if good then return { id = req.id, ok = true, result = r } end
    return { id = req.id, ok = false, error = r }
end
-- ---------- trace：状态切换与关键数值变化 ----------
-- 每个主流程状态都是一次性创建的 Ability，创建即进入该状态
NotifyOnNewObject("/Script/Bacchus.BCS_MainGameStateAbility", function(o)
    ExecuteInGameThreadAfterFrames(1, function()
        if not L.valid(o) then return end
        local n = L.class(o)
        if not n or L.name(o):find("^Default__") then return end
        n = n:match("GA_MainGameState_(.-)_C$") or n
        G.stateName, G.pickLock = n, nil
        T.log("phase", { state = n })
    end)
end)
local prev = {}
local function track()
    local s = G.subs()
    G.look(s)
    local cur = { map = L.map() }
    if s.prog then cur.coins, cur.lp, cur.level, cur.round = s.prog:GetCoin(), s.prog:GetLP(), s.prog:GetCurrentGameLevel(), s.prog:GetCurrentRoundIndex() end
    if s.main and s.main:IsInGamePhase() then
        local p, f = G.drinker(s.main.Player), G.drinker(s.main.Bartender)
        cur.turn = s.main.CurrentTurn
        if p then cur.player, cur.playerMax, cur.playerBust = p.alcohol, p.max, p.busted end
        if f then cur.fam, cur.famMax, cur.famBust = f.alcohol, f.max, f.busted end
        cur.hand = table.concat(L.arr(s.prog:GetCurrentSkillItems(), function(x) return x.bIsFaceDown and "?" or L.text(x.ItemName) end), ",")
        cur.famTricks = table.concat(L.arr(s.main:GetCurrentFamSkills(), function(x) return L.text(x.ItemName) end), "+")
        -- 干杯后翻开的杯子写进 trace：两边喝了什么、剩下什么
        if s.main.Player and L.valid(s.main.Player) then
            local function last(d) return table.concat(L.arr(d.DrinkerStatus:GetLastDrink().Drinks, function(x) return L.text(x.DrinkName) .. x.Alcohol end), "+") end
            cur.playerDrank, cur.famDrank = L.try(last, s.main.Player), L.try(last, s.main.Bartender)
        end
    end
    if s.search and s.search:IsInGamePhase() then cur.searchLeft = s.search.CurrentCanSearchCount end
    if s.dlg then local t = L.text(s.dlg.CurrentDialogueText) if t ~= "" and s.dlg:IsDialogueVisible() then cur.dialogue = t end end
    local diff, any = {}, false
    for k, v in pairs(cur) do if prev[k] ~= v then diff[k] = v any = true end end
    if any then diff.turnNow, diff.stateNow = cur.turn, G.stateName T.log("change", diff) end
    prev = cur
end

local frame = 0
local function tick()
    frame = frame + 1
    L.runQueue(function(err) log("queued action error: %s", tostring(err)) end)
    local ok, e = pcall(S.tick)
    if not ok then log("search error: %s", tostring(e)) S.task = nil end
    if frame % 6 == 0 then
        if G.speed ~= 1.0 then pcall(G.applySpeed) end
        ok, e = pcall(track)
        if not ok and frame % 300 == 0 then log("track error: %s", tostring(e)) end
    end
end
log("ready, trace=%s", T.path)
return { run = run, tick = tick }
