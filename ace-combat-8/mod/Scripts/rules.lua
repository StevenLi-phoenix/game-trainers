-- 把 config 换算成“字段 -> 新值”的规则。纯函数，不碰 UE 对象，便于单元测试。
local M = {}

local function atLeast(v) return function(o) return o < v and v or o end end
local function atMost(v) return function(o) return o > v and v or o end end
local function set(v) return function() return v end end
local function keep(o) return o end -- 用原值：开关关掉后能实时恢复

-- 武器蓝图默认对象：长度单位 cm，速度 cm/s
-- salvo：是否改成一次齐射多个目标
-- ground：对地导弹，用单独的加速度
function M.missile(cfg, salvo, ground)
    local range = cfg.LOCK_RANGE_KM * 100000.0
    local r = {
        { "LockonRange", atLeast(range) },
        { "TargetSelectionMidRange", atLeast(range) },
        { "LockonAngle", atLeast(cfg.LOCK_ANGLE + 0.0) },
        { "LockonInitialSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonMaximumSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonDelayBetweenSeekers", atMost(cfg.LOCK_STAGGER_SEC + 0.0) },
        { "LockonReductionInCloud", set(0.0) },
        { "LockonRangeReductionInCloud", set(0.0) },
        { "HomingReductionInCloud", set(0.0) },
        { "HomingCloudThreshold", set(0.0) },
        { "LifeTime", atLeast(cfg.MISSILE_LIFE_SEC + 0.0) },
        { "SpeedMaximum", atLeast(cfg.MISSILE_SPEED_KMH / 0.036) },
        { "Acceleration", atLeast((ground and cfg.AGM_ACCEL_KMHS or cfg.MISSILE_ACCEL_KMHS) / 0.036) },
        { "MaxRotationAngle", set(cfg.MISSILE_TURN_DEG + 0.0) }, -- 统一弧度，原版转得更急的也压下来
        { "ReducedHomingRotationAngle", set(cfg.TURN_EASE_DEG + 0.0) },
        { "MaxHomingAngle", atLeast(cfg.MISSILE_SEEKER_DEG + 0.0) },
        { "HomingForesightAmount", atLeast(cfg.MISSILE_LEAD + 0.0) },
        { "TrailTime", atLeast(cfg.TRAIL_LINGER_SEC + 0.0) },
    }
    local launch
    if cfg.VERTICAL_LAUNCH then
        launch = {
            -- 原版是正值：从弹舱往下掉的初速。取负即向上弹出
            { "InitialDropSpeed", set(-cfg.VLS_EJECT_MS * 100.0) },
            { "AccelerationDelayFromStart", set(cfg.VLS_IGNITE_SEC + 0.0) },
            { "HomingDelayFromStart", set(cfg.VLS_TURN_SEC + 0.0) },
            { "ReducedHomingDuration", set(cfg.VLS_TURN_SEC + cfg.TURN_EASE_SEC) }, -- 从发射算起
        }
    else
        launch = {
            { "InitialDropSpeed", keep },
            { "AccelerationDelayFromStart", atMost(0.15) },
            { "HomingDelayFromStart", atMost(0.15) },
            { "ReducedHomingDuration", set(0.15 + cfg.TURN_EASE_SEC) },
        }
    end
    for _, x in ipairs(launch) do r[#r + 1] = x end
    for _, x in ipairs({
        { "PotentialTargets", atLeast(cfg.MAX_TARGETS) },
        { "MaxLoadedCount", atLeast(cfg.MAX_TARGETS) }, -- 齐射模式下它就是锁定框数量
        { "bMultipleLockOn", set(true) },
        { "MultipleLockOnMaxNum", atLeast(cfg.MISSILES_PER_TARGET) },
        { "bFireAllInOneShot", set(true) },
        { "bCanUseSameSlot", set(true) }, -- 挂点数少于待发数时允许共用挂点（原版火箭弹舱的做法）
    }) do r[#r + 1] = { x[1], salvo and x[2] or keep } end
    return r
end

local function overlay(cfg, over)
    return over and setmetatable({}, { __index = function(_, k)
        local v = over[k]
        if v == nil then v = cfg[k] end
        return v
    end }) or cfg
end

-- 取某种武器的参数，优先级：OVERRIDES[武器] > PLANES[机体] > 通用值
function M.forWeapon(cfg, name, plane)
    local base = overlay(cfg, plane and cfg.PLANES and cfg.PLANES[plane])
    return overlay(base, cfg.OVERRIDES and cfg.OVERRIDES[name:match("^[^_]+")])
end

-- 飞机本身：极速 km/h。SpeedBreak 按原版 X-40 的比例（3150 / 2850）跟着抬
function M.flight(p)
    local r = {}
    if p.SPEED_MAX_KMH then
        r[#r + 1] = { "SpeedMax", atLeast(p.SPEED_MAX_KMH + 0.0) }
        r[#r + 1] = { "SpeedBreak", atLeast(p.SPEED_MAX_KMH * 1.105) }
    end
    for field, mult in pairs({ AcceleR = p.ACCEL_MULT, DeceleR = p.DECEL_MULT, DeceleR_LowSpeed = p.DECEL_LOW_MULT }) do
        r[#r + 1] = { field, function(o) return o * mult end }
    end
    -- 转向率按 10 个速度档插值，原版最高一档只到 3150 km/h。把 6~9 档（1700 km/h 以上）按极速比例拉伸，
    -- 并给足转向率；低速档不动，保住降落和瞄准的手感
    if p.TURN_PITCH then
        local stretch = (p.SPEED_MAX_KMH or 2850) / 2850
        for i = 6, 9 do
            r[#r + 1] = { "SpeedGraph" .. i, function(o) return o * math.max(stretch, 1) end }
            r[#r + 1] = { "SpeedRot" .. i .. ".X", atLeast(p.TURN_PITCH + 0.0) }       -- 俯仰
            r[#r + 1] = { "SpeedRot" .. i .. ".Y", atLeast(p.TURN_PITCH * 0.5) }       -- 偏航
        end
    end
    return r
end

-- 无人机：锁定、射程、飞行能力和站位，不碰激光伤害
function M.uav(cfg)
    return {
        -- 对空：在目标外刹住，不贴脸。距离是米；减速值游戏会先乘 0.036 再当 cm/s² 用（实机：填 11111，每秒只减 14.5 km/h）
        { "DecelerationDistance", set(cfg.UAV_BRAKE_AT_M + 0.0) },
        { "DecelerationSpeed", set(cfg.UAV_BRAKE_KMHS / 0.036 / 0.036) },
        -- 对地保持原版。实机试过放大：会停在 5.8 km 外不动
        { "DecelerationDistance_Ground", keep },
        { "DecelerationSpeed_Ground", keep },
        { "MaxLoadedCount", atLeast(cfg.UAV_COUNT) }, -- 齐射模式下 = 锁定框数 = 放出的架数
        { "PotentialTargets", atLeast(cfg.UAV_COUNT) },
        { "bCanUseSameSlot", cfg.UAV_COUNT > 4 and set(true) or keep }, -- 机翼下只有 4 个挂点
        { "LockonAngle", atLeast(cfg.LOCK_ANGLE + 0.0) },
        { "LockonInitialSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonMaximumSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonDelayBetweenSeekers", atMost(cfg.LOCK_STAGGER_SEC + 0.0) },
        { "LockonRange", atLeast(cfg.UAV_RANGE_KM * 100000.0) },
        { "TargetSelectionMidRange", atLeast(cfg.UAV_RANGE_KM * 100000.0) },
        { "LifeTime", atLeast(cfg.UAV_LIFE_SEC + 0.0) },
        { "AttackTime", atLeast(cfg.UAV_LIFE_SEC + 0.0) },
        { "SpeedMaximum", set(cfg.UAV_SPEED_KMH / 0.036) }, -- 比原版慢，所以直接设
        { "Acceleration", keep },
        { "MaxRotationAngle", atLeast(cfg.UAV_TURN_DEG + 0.0) },
        { "MaxHomingAngle", atLeast(cfg.MISSILE_SEEKER_DEG + 0.0) },
    }
end

-- 无人机挂的激光：一架只打一发，原版亮 6.8 秒就灭。只改时长，不改每跳伤害
function M.uavLaser(cfg)
    return { { "LifeTime", atLeast(cfg.UAV_LIFE_SEC + 0.0) } }
end

-- 所有武器通用
function M.reload(cfg)
    return {
        { "LoadTime", atMost(cfg.RELOAD_SEC) },
        { "VolleyRestInterval", atMost(cfg.RELOAD_SEC) },
    }
end

-- DT_WeaponSettings 的休闲/简单难度行会覆盖 MSL 的蓝图值；这里单位是 m、km/h
function M.difficultyRow(cfg)
    local m = cfg.LOCK_RANGE_KM * 1000.0
    return {
        { "LoadTime", atMost(cfg.RELOAD_SEC) },
        { "LockonRangeInMeters", atLeast(m) },
        { "TargetSelectionMidRangeInMeters", atLeast(m) },
        { "LockonAngle", atLeast(cfg.LOCK_ANGLE + 0.0) },
        { "LockonInitialSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonMaximumSpeed", atLeast(cfg.LOCK_SPEED + 0.0) },
        { "LockonReductionInCloud", set(0.0) },
        { "LockonRangeReductionInCloud", set(0.0) },
        { "HomingReductionInCloud", set(0.0) },
        { "HomingCloudThreshold", set(0.0) },
        { "LifeTime", atLeast(cfg.MISSILE_LIFE_SEC + 0.0) },
        { "SpeedMaxKmph", atLeast(cfg.MISSILE_SPEED_KMH + 0.0) },
        { "AccelerationKmph", atLeast(cfg.MISSILE_ACCEL_KMHS + 0.0) },
        { "MaxRotationAngle", set(cfg.MISSILE_TURN_DEG + 0.0) },
        { "MaxHomingAngle", atLeast(cfg.MISSILE_SEEKER_DEG + 0.0) },
        { "HomingForesightAmount", atLeast(cfg.MISSILE_LEAD + 0.0) },
    }, {
        { "PotentialTargets", cfg.MSL_SALVO and atLeast(cfg.MAX_TARGETS) or keep },
        { "bMultipleLockOn", cfg.MSL_SALVO and set(true) or keep },
        { "MultipleLockOnMaxNum", cfg.MSL_SALVO and atLeast(cfg.MISSILES_PER_TARGET) or keep },
    }
end

-- 机体目标选择组件：任务里第三档距离上限原版 15 km。只提这一项，实机已能 35 km 锁定击落；
-- TargetRangeLimitInMeter 不限制锁定（原值 15 km 时同样成立），跟着改只为一致
function M.targetSelection(cfg)
    return {
        { "AC8OP_TargetDistanceLimit2", atLeast(cfg.LOCK_RANGE_KM * 100000.0) }, -- cm
        { "TargetRangeLimitInMeter", atLeast(cfg.LOCK_RANGE_KM * 1000.0) },      -- m
    }
end

-- DT_Difficulty 每个难度一行
function M.difficulty(cfg)
    return { { "bEnableMainWeaponUnlimitedLoadCount", cfg.INFINITE_MSL and set(true) or keep } }
end

-- 机体参数表的 SPWeaponInfoN：两个备弹数对应装在特殊武器 1 / 2 号位
function M.specialAmmo(cfg)
    return { { "SpWeaponLoadCount1", atLeast(cfg.SPECIAL_AMMO) }, { "SpWeaponLoadCount2", atLeast(cfg.SPECIAL_AMMO) } }
end

-- 标准导弹的发射姿态修正（F-22A 原版就用它把导弹抬高 7 度）
function M.shotRotation(cfg)
    return { { "Pitch", cfg.VERTICAL_LAUNCH and set(cfg.VLS_MSL_PITCH + 0.0) or keep } }
end

function M.weaponActivator(cfg)
    return { { "FlareReloadTime", atMost(cfg.FLARE_RELOAD_SEC) } }
end

return M
