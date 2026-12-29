-- 栅格寻路：用角色自己的碰撞配置（Pawn）做胶囊体检测得到可走格子，再做 A*。游戏没有导航网格。
local L = require("lib")
local N = {}
local STEP = 25.0
local BLACK = { R = 0, G = 0, B = 0, A = 0 }

local function key(i, j) return i * 4096 + j end

-- 返回世界坐标路点表；终点是"能走到的格子里离目标最近的"
function N.path(c, to)
    local me, cap, k = c:K2_GetActorLocation(), c.CapsuleComponent, L.kismet("KismetSystemLibrary")
    local prof, r, h, pc = cap:GetCollisionProfileName(), cap.CapsuleRadius * 0.95, cap.CapsuleHalfHeight * 0.8, L.pc()
    local M = 350.0
    local x0, x1 = math.min(me.X, to.X) - M, math.max(me.X, to.X) + M
    local y0, y1 = math.min(me.Y, to.Y) - M, math.max(me.Y, to.Y) + M
    local function pos(i, j) return me.X + i * STEP, me.Y + j * STEP end
    local cache = {}
    local function free(i, j)
        local q = key(i + 1000, j + 1000)
        if cache[q] == nil then
            local x, y = pos(i, j)
            if x < x0 or x > x1 or y < y0 or y > y1 then cache[q] = false
            else cache[q] = not k:CapsuleTraceSingleByProfile(pc, { X = x, Y = y, Z = me.Z }, { X = x + 1.0, Y = y, Z = me.Z }, r, h, prof, false, { c }, 0, {}, true, BLACK, BLACK, 0.0) end
        end
        return cache[q]
    end
    -- 从脚下洪泛（Dijkstra，8 邻接，斜走要求两侧都空），同时记下离目标最近的可达格
    local open, dist, from, best = { { 0, 0, 0.0 } }, { [key(1000, 1000)] = 0.0 }, {}, nil
    cache[key(1000, 1000)] = true
    local head = 1
    while head <= #open do
        local n = open[head]
        head = head + 1
        local i, j = n[1], n[2]
        local x, y = pos(i, j)
        local d = math.sqrt((x - to.X) ^ 2 + (y - to.Y) ^ 2)
        if not best or d < best.d - 1 then best = { i = i, j = j, d = d } end
        for di = -1, 1 do for dj = -1, 1 do
            if (di ~= 0 or dj ~= 0) and free(i + di, j + dj) and (di == 0 or dj == 0 or (free(i + di, j) and free(i, j + dj))) then
                local q, nd = key(i + di + 1000, j + dj + 1000), dist[key(i + 1000, j + 1000)] + ((di ~= 0 and dj ~= 0) and 1.414 or 1.0)
                if not dist[q] or nd < dist[q] - 0.01 then
                    dist[q], from[q] = nd, { i, j }
                    open[#open + 1] = { i + di, j + dj }
                end
            end
        end end
        if #open > 60000 then break end
    end
    local path, i, j = {}, best.i, best.j
    while not (i == 0 and j == 0) do
        local x, y = pos(i, j)
        table.insert(path, 1, { X = x, Y = y })
        local p = from[key(i + 1000, j + 1000)]
        if not p then break end
        i, j = p[1], p[2]
    end
    return path, best.d
end
return N
