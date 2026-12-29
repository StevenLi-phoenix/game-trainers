-- PukeyBridge：游戏内命令桥的入口。
-- 传输：文件信箱。客户端写 ipc/req.json（先写 .tmp 再改名），这里在游戏线程每帧检查一次，结果写 ipc/res-<id>.json。
-- 主体在 app.lua。主体加载失败时这里仍会应答，并接受 mod.reload，改好 Lua 后不用重启游戏。
local json = require("json")
local DIR = debug.getinfo(1, "S").source:match("^@(.*)[/\\]Scripts[/\\]")
local IPC = DIR .. "/ipc/"
local function log(fmt, ...) print(string.format("[PukeyBridge] " .. fmt .. "\n", ...)) end

local loaded, app = pcall(require, "app")
if not loaded then log("app failed to load: %s", tostring(app)) end

local function run(req)
    if loaded then return app.run(req) end
    if req.cmd == "mod.reload" then RestartCurrentMod() return { id = req.id, ok = true, result = "reloading" } end
    return { id = req.id, ok = false, error = "bridge failed to load, fix the Lua and send mod.reload: " .. tostring(app) }
end
local function pump()
    local f = io.open(IPC .. "req.json", "rb")
    if not f then return end
    local raw = f:read("a") f:close()
    os.remove(IPC .. "req.json")
    local ok, req = pcall(json.decode, raw)
    if not ok then log("bad request: %s", tostring(req)) return end
    local path = IPC .. "res-" .. tostring(req.id) .. ".json"
    local o = assert(io.open(path .. ".tmp", "wb"))
    o:write(json.encode(run(req))) o:close()
    os.rename(path .. ".tmp", path)
end

LoopInGameThreadAfterFrames(1, function()
    local ok, e = pcall(pump)
    if not ok then log("pump error: %s", tostring(e)) end
    if loaded then app.tick() end
end)
log("loaded, ipc=%s app=%s", IPC, tostring(loaded))
