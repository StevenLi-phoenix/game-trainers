-- 机体参数表 DT_PlayerParameter_*：每行有一个 LevelParameter 数组，每个升级等级各存一份
-- 备弹（SPWeaponInfo1~4）和飞行参数（FlightEnginePlayerParameter），所以每一级都要改。
local M = {}

-- 需要改的机体：{ { plane=, short=, path=, slots={第几个特殊武器...}, flight=bool } }
function M.targets(cfg, specials)
    local out = {}
    for _, p in ipairs(specials) do
        local short = p.plane:match("^%w+_(.+)$")
        local own, slots = cfg.PLANES[short], {}
        for slot, weapon in ipairs(p) do
            for _, want in ipairs(cfg.INFINITE_SPECIAL) do
                if weapon == want then slots[#slots + 1] = slot end
            end
        end
        local flight = own ~= nil and (own.SPEED_MAX_KMH ~= nil or own.ACCEL_MULT ~= nil)
        if #slots > 0 or flight then
            out[#out + 1] = { plane = p.plane, short = short, path = p.table, slots = slots, flight = flight }
        end
    end
    return out
end

-- getTable(path) 返回数据表；fn(key, 可读写对象)。返回没处理成的清单
function M.each(cfg, specials, getTable, fn)
    local missing = {}
    for _, t in ipairs(M.targets(cfg, specials)) do
        local ok, err = pcall(function()
            local dt = assert(getTable(t.path), "表没加载")
            local rows = dt:GetRowNames()
            assert(#rows > 0, "没有行")
            for _, row in ipairs(rows) do
                local count = #dt:FindRow(row).LevelParameter
                assert(count > 0, "LevelParameter 为空")
                for level = 1, count do
                    -- 每次读写都从数据表重新取，保证回读核对的是表里的真实值，不是拷贝
                    -- 字段名可以带一层结构体，如 "SpeedRot6.X"
                    local function proxy(field)
                        local function at(k)
                            local o = dt:FindRow(row).LevelParameter[level][field]
                            local outer, inner = k:match("^(.-)%.(.+)$")
                            if outer then return o[outer], inner end
                            return o, k
                        end
                        return setmetatable({}, {
                            __index = function(_, k) local o, f = at(k); return o[f] end,
                            __newindex = function(_, k, v) local o, f = at(k); o[f] = v end,
                        })
                    end
                    for _, slot in ipairs(t.slots) do
                        fn(string.format("ammo:%s:%s:%d:L%d", t.plane, row, slot, level), proxy("SPWeaponInfo" .. slot))
                    end
                    if t.flight then fn(string.format("flight:%s:%s:L%d", t.short, row, level), proxy("FlightEnginePlayerParameter")) end
                end
            end
        end)
        if not ok then missing[#missing + 1] = "plane:" .. t.plane .. "(" .. tostring(err):match("[^:]*$") .. ")" end
    end
    return missing
end

return M
