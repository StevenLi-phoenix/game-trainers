-- Turbo: fast-forward Balatro for bots.
-- Every frame runs the game's update STEPS times and raises GAMESPEED while it runs, so event
-- queues, eases and state machines finish in a frame or two. Sounds are skipped while on.
-- Config: turbo.cfg in this folder ("steps=40\nspeed=64\non=1"); F6 toggles at runtime.
local mod = SMODS.current_mod
TURBO = { on = true, steps = 40, speed = 64 }

local function read_cfg()
  local txt = NFS.read(mod.path .. 'turbo.cfg')
  if not txt then return end
  for k, v in txt:gmatch('(%w+)%s*=%s*([%w%.]+)') do
    if k == 'on' then TURBO.on = v == '1' or v == 'true'
    elseif TURBO[k] ~= nil then TURBO[k] = tonumber(v) or TURBO[k] end
  end
end
read_cfg()

local inner_update = love.update
function love.update(dt)
  if not (TURBO.on and G and G.SETTINGS) then return inner_update(dt) end
  local saved = G.SETTINGS.GAMESPEED
  G.SETTINGS.GAMESPEED = TURBO.speed
  for _ = 1, TURBO.steps do
    local ok, e = pcall(inner_update, dt)
    if not ok then G.SETTINGS.GAMESPEED = saved; error(e) end
  end
  G.SETTINGS.GAMESPEED = saved
end

local inner_play_sound = play_sound
function play_sound(...)
  if TURBO.on then return end
  return inner_play_sound(...)
end

local inner_key = love.keypressed
function love.keypressed(key, ...)
  if key == 'f6' then
    TURBO.on = not TURBO.on
    print('Turbo ' .. (TURBO.on and 'on' or 'off'))
    return
  end
  return inner_key(key, ...)
end

-- No frame cap beyond what vsync allows; vsync off while turbo is on.
G.FPS_CAP = 1000
pcall(function() love.window.setVSync(0) end)
sendDebugMessage('Turbo loaded: steps=' .. TURBO.steps .. ' speed=' .. TURBO.speed .. ' on=' .. tostring(TURBO.on), mod.id)
