-- 两代 API 的差异全部收在这里，其余模块只用 B.C。
return function(B)
	local C = {}
	B.C = C
	local tf2 = B.game == "tf2"

	-- 先判断再调用：这个引擎里每抛一次错都会写 minidump，不能拿 pcall 当条件分支
	function C.inGame()
		return api.engine ~= nil and api.cmd ~= nil and api.res ~= nil and api.engine.util ~= nil
	end
	function C.need()
		if not C.inGame() then error("not in a running game (menu or loading); use session.new / session.load", 0) end
	end
	-- 战役关卡通过禁用菜单、限制车型来规定能建什么；桥直接发命令会绕过这些限制，所以战役里不许建造和购买
	function C.mission()
		if not C.inGame() then return false end
		if tf2 then
			local m = api.gui.util.getById("menu.medalsButton")
			return m ~= nil and m:isVisible()
		end
		return api.engine.util.hasStartedAsMission()
	end
	function C.free()
		C.need()
		if C.mission() then error("campaign mission: building and buying through the bridge is refused, because it would bypass the mission's own restrictions. Use ui.* on the visible menus instead", 0) end
	end
	function C.T() return api.type.ComponentType end
	function C.comp(e, name)
		-- TF3 对已经消失的实体会抛错，TF2 返回 nil
		if not tf2 and (e == nil or e < 0 or not api.engine.entityExists(e)) then return nil end
		return api.engine.getComponent(e, api.type.ComponentType[name])
	end
	function C.exists(e) return e ~= nil and e >= 0 and api.engine.entityExists(e) end
	function C.player() return api.engine.util.getPlayer() end
	function C.world() return api.engine.util.getWorld() end
	function C.name(e)
		if not tf2 then return api.engine.entityExists(e) and api.engine.util.getEntityName(e) or nil end
		local n = C.comp(e, "NAME")
		return n and n.name or nil
	end
	-- 归属记在建筑上；车站、车库这类子实体自己没有 PLAYER_OWNED
	function C.owner(e)
		local o = C.comp(e, "PLAYER_OWNED")
		if o then return o.player end
		local sc = api.engine.system.streetConnectorSystem
		local con
		if C.comp(e, "STATION") then con = sc.getConstructionEntityForStation(e)
		elseif C.comp(e, "VEHICLE_DEPOT") then con = sc.getConstructionEntityForDepot(e) end
		if con and con >= 0 then
			o = C.comp(con, "PLAYER_OWNED")
			return o and o.player
		end
		-- 路边停靠点挂在街道边上，都是玩家建的
		if C.comp(e, "STATION") then return C.player() end
	end
	function C.mine(e) return C.owner(e) == C.player() end
	function C.round(x, d) local m = 10 ^ (d or 0) return math.floor(x * m + 0.5) / m end
	function C.xyz(v)
		if not v then return nil end
		return B.arr({ C.round(v.x or v[1], 1), C.round(v.y or v[2], 1), C.round(v.z or v[3] or 0, 1) })
	end
	-- 调试用：把旧接口返回的纯表原样转出（userdata 只标记，不展开）
	function B.dump(v, d)
		d = d or 0
		local t = type(v)
		if t == "table" then
			if d > 6 then return "..." end
			local o = {}
			for k, x in pairs(v) do o[tostring(k)] = B.dump(x, d + 1) end
			return o
		end
		return t == "userdata" and "<userdata>" or v
	end
	function C.dist(a, b) local dx, dy = a[1] - b[1], a[2] - b[2] return math.sqrt(dx * dx + dy * dy) end

	-- ---------------- 命令：统一成 C.send(cmd) 等到执行结果
	local M = {}
	C.make = M
	if tf2 then
		setmetatable(M, { __index = function(_, k) return api.cmd.make[k] end })
	else
		local map = {
			buildProposal = "makeWorldBuildProposalCmd", buyVehicle = "makeVehicleBuyCmd", createLine = "makeLineCreateCmd",
			updateLine = "makeLineUpdateCmd", deleteLine = "makeLineDestroyCmd", setLine = "makeVehicleSetLineCmd",
			sellVehicle = "makeVehicleSellCmd", sendToDepot = "makeVehicleSendToDepotCmd", reverseVehicle = "makeVehicleReverseCmd",
			replaceVehicle = "makeVehicleReplaceCmd", setUserStopped = "makeVehicleSetStoppedByUserCmd", setGameSpeed = "makeGameSetSpeedCmd",
			setName = "makeEntitySetNameCmd", setColor = "makeEntitySetColorCmd", sendScriptEvent = "makeScriptingSendEventCmd",
		}
		setmetatable(M, { __index = function(_, k) return api.cmd[map[k] or error("no TF3 command for " .. tostring(k), 0)] end })
		M.buildProposal = function(p, ctx, ignore) return api.cmd.makeWorldBuildProposalCmd(p, ctx, ignore, true) end
		M.sellVehicle = function(v) return api.cmd.makeVehicleSellCmd({ v }) end
	end
	-- 只能在 async 命令里用。返回 ok, 命令对象, 新实体列表
	function C.send(cmd, seconds)
		local res, ok, ents = B.await(function(done) api.cmd.sendCommand(cmd, function(r, s, e) done(r, s, e) end) end, seconds or 30, "command result")
		return ok, res, ents
	end

	-- ---------------- 时间、资金
	function C.time()
		local gt = C.comp(C.world(), "GAME_TIME")
		local d = gt and api.engine.util.getCalendarDate(gt.gameTime)
		local gs = C.comp(C.world(), "GAME_SPEED")
		local t = gt and (gt.gameTime or 0) or 0
		return {
			date = d and string.format("%d-%02d-%02d", d.year, d.month, d.day) or nil,
			year = d and d.year, seconds = math.floor(t / 1000), yearSeconds = api.util.getDefaultYearDuration and api.util.getDefaultYearDuration() / 1000, speed = gs and gs.speedup, msPerDay = gs and gs.millisPerDay,
		}
	end
	if tf2 then
		C.time = function()
			return B.onMain(function()
				local g = game.interface.getGameTime()
				return { date = string.format("%d-%02d-%02d", g.date.year, g.date.month, g.date.day), year = g.date.year, seconds = math.floor(g.time), speed = game.interface.getGameSpeed(), msPerDay = game.interface.getMillisPerDay() }
			end)
		end
	end
	function C.money()
		if tf2 then
			return B.onMain(function()
				local p = game.interface.getEntity(api.engine.util.getPlayer())
				return { balance = p.balance, loan = p.loan }
			end)
		end
		return { balance = api.engine.util.finance.getPlayersBalance(C.player()) }
	end
	function C.balance() return C.money().balance end
	B.gameTime = function() if C.inGame() then return C.time().date end end

	-- ---------------- 资源库
	local cargoCache
	function C.cargos()
		if cargoCache then return cargoCache end
		local byId, byName = {}, {}
		for i, _ in pairs(api.res.cargoTypeRep.getAll()) do
			local c = api.res.cargoTypeRep.get(i)
			if c then
				local key = c.id or api.res.cargoTypeRep.getName(i)
				key = tostring(key):gsub("^.*/", ""):gsub("%.cargo.*$", ""):upper()
				byId[i] = { id = i, key = key, name = c.name }
				byName[key] = i
			end
		end
		cargoCache = { byId = byId, byName = byName }
		return cargoCache
	end
	function C.cargoKey(id) local c = C.cargos().byId[id] return c and c.key or tostring(id) end
	function C.cargoId(key)
		local id = C.cargos().byName[tostring(key):upper()]
		if not id then error("unknown cargo " .. tostring(key), 0) end
		return id
	end

	C.CARRIER = { ROAD = 0, RAIL = 1, TRAM = 2, AIR = 3, WATER = 4 }
	C.CARRIER_NAME = { [0] = "road", [1] = "rail", [2] = "tram", [3] = "air", [4] = "water" }
end
