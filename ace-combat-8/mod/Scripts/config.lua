-- AC8 OP 机体参数。游戏运行时改这个文件，存盘后约 1 秒自动生效（锁定类参数要切一次武器刷新）。
-- 游戏里读的是 <游戏>\Game\Binaries\Win64\ue4ss\Mods\AC8OP\Scripts\config.lua；
-- 本目录这份是模板，每次从 Launch-AC8-OP.cmd 启动时复制过去。
-- “提升型”参数只会往强了改：原版更强的武器保留原值。
return {
    -- 1. 锁定
    LOCK_RANGE_KM       = 50,    -- 锁定距离（原版 2~10 km）
    LOCK_ANGLE          = 180,   -- 锁定半角：90 = 整个前半球，180 = 全向（原版 27.5~45，QAAM 120）
    LOCK_SPEED          = 5400,  -- 锁定框移动速度，度/秒（原版 60~640）。每帧位移要小于 180 度，别超过 5400
    LOCK_STAGGER_SEC    = 0,     -- 多目标时逐个分配目标的间隔（原版 0.15~0.5 秒），0 = 每帧一个
    MAX_TARGETS         = 8,     -- 同时锁定目标数。原版 8AAM/8AGM 用的就是 8，HUD 按 8 个锁定框做的
    MISSILES_PER_TARGET = 2,     -- 目标不够时同一目标最多吃几发（原版 8AGM 为 2）
    -- 自动跳过已有足够导弹在飞的目标，下一轮直接锁新目标
    SKIP_ENGAGED_AIR    = false, -- 对空：不跳过，可以对着同一批目标连续集火
    SKIP_ENGAGED_GROUND = true,  -- 对地：跳过，打完一片自动换下一片
    SKIP_DAMAGE_FACTOR  = 1.0,   -- 在飞伤害 x 这个系数 >= 目标血量才算“够了”。调大 = 更早换目标，调小 = 多补几发
    SKIP_INTERVAL_SEC   = 0.25,  -- 两次自动换目标的最短间隔
    MSL_SALVO           = true,  -- 标准导弹 MSL 也一次齐射多目标；false = 保持一次一发

    -- 2. 导弹飞行：慢一点、弯一点，天上才会铺满尾迹
    MISSILE_LIFE_SEC    = 60,    -- 追踪时间（原版 9~25 秒）
    MISSILE_SPEED_KMH   = 4500,  -- 极速下限（原版 3600~8000）。想要秒杀感就调到 10800
    MISSILE_ACCEL_KMHS  = 900,   -- 每秒加速（原版 400~3000）
    AGM_ACCEL_KMHS      = 4000,  -- 对地导弹（4/6/8AGM、LAGM）单独的每秒加速（原版 650~850）。约 1 秒冲到极速
    -- 转向分两段：缓入段慢慢拧，画出大弧线；之后用满转向率咬住目标。
    -- 转弯半径 = 速度 / 转向率。末段半径太大（实机 800 多米）打偏后就会一直绕圈，所以末段要给足
    MISSILE_TURN_DEG    = 400,   -- 末段每秒转向（原版 40~150），所有导弹统一。4500 km/h 时半径约 180 米
    TURN_EASE_SEC       = 2.0,   -- 缓入段时长。越长弧线越大，0 = 不缓入
    TURN_EASE_DEG       = 60,    -- 缓入段每秒转向。越小弧线越大
    MISSILE_SEEKER_DEG  = 180,   -- 导引头半角，目标出视野就丢（原版 65~150）
    MISSILE_LEAD        = 1.0,   -- 提前量，1 = 直接飞向拦截点

    -- 单独给某种武器换参数，名字见 specials.lua（msl = 标准导弹）。没写的项沿用上面的通用值
    OVERRIDES = {
        -- QAAM：大离轴格斗弹，弹出后立刻急转，不走大弧线
        qaam = { MISSILE_TURN_DEG = 900, TURN_EASE_SEC = 0.2, TURN_EASE_DEG = 200, VLS_IGNITE_SEC = 0.15, VLS_TURN_SEC = 0.15 },
    },

    -- 单独给某架机体换参数，名字是 specials.lua 里 plane 的后半段。
    -- SPEED_MAX_KMH、ACCEL_MULT、DECEL_MULT、DECEL_LOW_MULT、TURN_PITCH 是飞机本身的性能，下次出击生效；
    -- 其余项只在开这架飞机时覆盖通用值。
    PLANES = {
        -- X-40：原版极速 2850，开加力约 3420。加力倍率 1.2 照旧，所以这里实际能到约 7200。
        -- 导弹跟着提速，否则飞机会追上自己打出去的导弹；转向也要跟上，否则打偏后绕大圈
        x40a = { SPEED_MAX_KMH = 6000, ACCEL_MULT = 4,
                 DECEL_MULT = 5, DECEL_LOW_MULT = 2, -- 减速倍率：高速 / 低速。低速给小一点，避免降落时一收油就失速
                 TURN_PITCH = 560, -- 原版 1400 km/h 时最高 280，3150 km/h 时只剩 122。越大转弯半径越小
                 MISSILE_SPEED_KMH = 9000, MISSILE_ACCEL_KMHS = 3000, MISSILE_TURN_DEG = 900, TURN_EASE_DEG = 150, TURN_EASE_SEC = 0.8 },
    },

    -- X-40 的 UAVT 无人机：停在目标两公里外，机头对着目标用激光照。激光射程 4 km。
    -- 实机记录：机头正对目标、距离 900~2500 米时激光 95% 的时间亮着；贴到 300 米内只有 16%，几乎打不中
    UAV_COUNT           = 8,     -- 一次放出几架、同时锁几个目标（原版 4）
    UAV_RANGE_KM        = 30,    -- 锁定距离
    UAV_SPEED_KMH       = 2400,  -- 极速（原版 4350）
    UAV_TURN_DEG        = 300,   -- 每秒转向（原版 75）
    UAV_BRAKE_AT_M      = 2000,  -- 离空中目标多近开始刹车（原版 3500）
    UAV_BRAKE_KMHS      = 1500,  -- 对空中目标每秒减多少 km/h（原版约 2，等于没有）
    UAV_LIFE_SEC        = 60,    -- 出击时间。攻击时间（原版 7.7 秒）和激光时长（原版 6.8 秒）都跟着它，不然打完几秒就只会兜圈

    -- 3. 垂直发射：先往上弹出，再点火转向目标
    VERTICAL_LAUNCH     = true,
    VLS_EJECT_MS        = 80,    -- 向上弹射速度，米/秒
    VLS_IGNITE_SEC      = 0.35,  -- 弹出多久后点火
    VLS_TURN_SEC        = 0.5,   -- 弹出多久后开始转向目标
    VLS_MSL_PITCH       = 80,    -- 标准导弹的发射仰角，90 = 垂直向上

    -- 4. 尾迹
    TRAIL_SLOWMO        = 0.25,  -- 尾烟时间流速，0.25 = 停留约 4 倍；1 = 原版
    TRAIL_LINGER_SEC    = 20,    -- 导弹消失后尾烟至少保留多久

    -- 5. 无冷却、无限备弹
    RELOAD_SEC          = 0.05,  -- 主武器/特殊武器/炸弹/电子战装填时间。不用 0，避免 HUD 进度条除以零
    FLARE_RELOAD_SEC    = 1.0,   -- 热焰弹装填（原版 30 秒）
    INFINITE_MSL        = true,  -- 标准导弹无限备弹（游戏自带的难度开关）
    INFINITE_SPECIAL    = { "8aam", "6aam", "4aam", "laam", "8agm", "6agm", "4agm", "lagm", "4uav" }, -- 无限备弹的特殊武器，名字见 specials.lua；{} = 都不开
    SPECIAL_AMMO        = 9999,  -- 游戏没有特殊武器的无限开关，用一个打不完的备弹数代替
}
