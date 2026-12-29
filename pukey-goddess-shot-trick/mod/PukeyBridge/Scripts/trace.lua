-- 结构化 trace：每行一条 JSON，写到 logs/trace-<启动时间>.jsonl。客户端 `pukey trace` 查询。
local json = require("json")
local L = require("lib")
local T = { seq = 0 }
local path

function T.open(dir) path = dir .. "/logs/trace-" .. os.date("%Y%m%d-%H%M%S") .. ".jsonl" T.path = path end
function T.log(kind, data)
    T.seq = T.seq + 1
    local e = { seq = T.seq, t = os.date("%H:%M:%S"), kind = kind }
    for k, v in pairs(data or {}) do e[k] = v end
    local f = io.open(path, "ab")
    if f then f:write(json.encode(e), "\n") f:close() end
end
return T
