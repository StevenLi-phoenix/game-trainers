-- 读原值 -> 按规则算新值 -> 写入 -> 回读核对；记下原值，可整体还原。
local M = {}
local originals = {} -- [key][field] = 原值（只存标量，不存 UE 对象）

local function same(a, b)
    if type(a) ~= type(b) then return false end
    if type(a) == "number" then return math.abs(a - b) <= math.max(1e-4, math.abs(b) * 1e-5) end
    return a == b
end
M.same = same

-- 返回 { written=, ok=, failed={"字段: 原因"}, changes={"字段 旧->新"} }
function M.apply(key, object, rules)
    local res = { written = 0, ok = 0, failed = {}, changes = {} }
    originals[key] = originals[key] or {}
    local saved = originals[key]
    for _, rule in ipairs(rules) do
        local field, compute = rule[1], rule[2]
        local ok, err = pcall(function()
            local current = object[field]
            local t = type(current)
            assert(t == "number" or t == "boolean", "字段不存在或类型不对 (" .. t .. ")")
            -- 重复执行时始终从原值计算；若对象被重新加载，current 会等于原值
            if saved[field] == nil then saved[field] = current end
            local target = compute(saved[field])
            assert(type(target) == t, "新值类型不匹配")
            if math.type(saved[field]) == "integer" then target = math.floor(target) end
            if not same(current, target) then
                object[field] = target
                res.written = res.written + 1
                res.changes[#res.changes + 1] = string.format("%s %s->%s", field, tostring(current), tostring(target))
            end
            assert(same(object[field], target), "写入后回读不一致: " .. tostring(object[field]))
            res.ok = res.ok + 1
        end)
        if not ok then res.failed[#res.failed + 1] = field .. ": " .. tostring(err) end
    end
    return res
end

function M.restore(key, object)
    local saved, n, failed = originals[key], 0, {}
    if not saved then return 0, failed end
    for field, value in pairs(saved) do
        local ok, err = pcall(function()
            if not same(object[field], value) then object[field] = value; n = n + 1 end
            assert(same(object[field], value), "还原后回读不一致")
        end)
        if not ok then failed[#failed + 1] = field .. ": " .. tostring(err) end
    end
    return n, failed
end

function M.hasOriginal(key) return originals[key] ~= nil end
function M._reset() originals = {} end

return M
