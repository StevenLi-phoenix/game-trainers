-- 线路与车辆：建线、改线、买车、上线、替换、出售、统计。
return function(B)
	local C = B.C
	local tf2 = B.game == "tf2"
	local K = {}
	B.K = K
	-- 旧接口按栈上的参数个数校验，多传一个 nil 都会报错
	local function legacy(name, ...)
		local a, n = { ... }, select("#", ...)
		return B.onMain(function()
			local f = game.interface[name]
			if n == 0 then return f() elseif n == 1 then return f(a[1]) elseif n == 2 then return f(a[1], a[2]) end
			return f(a[1], a[2], a[3])
		end)
	end

	-- 车库服务哪种载具。TF3 的 carrier 字段不填，要看 transportModes
	function K.depotCarrier(d)
		if tf2 then return d.carrier end
		local TM = api.type["enum"].TransportMode
		local m = d.transportModes
		if m[TM.TRUCK] or m[TM.BUS] then return 0 end
		if m[TM.TRAIN] or m[TM.ELECTRIC_TRAIN] then return 1 end
		if m[TM.TRAM] or m[TM.ELECTRIC_TRAM] then return 2 end
		return 4
	end
	function K.isCargo(id, s)
		if tf2 then return s.cargo end
		return api.engine.util.station.isStationOfType(id, true)
	end
	local STATE = { [0] = "in_depot", "en_route", "at_terminal", "going_to_depot" }
	local LOAD = { any = 1, all = 2, available = 0 }

	function K.vehicle(id)
		local v = C.comp(id, "TRANSPORT_VEHICLE")
		if not v then return nil end
		local models = B.arr()
		for _, p in ipairs(v.transportVehicleConfig.vehicles) do models[#models + 1] = (api.res.modelRep.getName(p.part.modelId):gsub("^.*/", ""):gsub("%.mdl$", "")) end
		return {
			id = id, name = C.name(id), carrier = C.CARRIER_NAME[tonumber(tostring(v.carrier))], models = models, line = v.line >= 0 and v.line or nil, stop = v.stopIndex,
			state = STATE[tonumber(tostring(v.state))] or tostring(v.state), stopped = v.userStopped or nil, noPath = v.noPath or nil, depot = v.depot >= 0 and v.depot or nil,
		}
	end
	function K.lineIds()
		local o = {}
		for _, id in pairs(api.engine.system.lineSystem.getLinesForPlayer(C.player())) do o[#o + 1] = id end
		table.sort(o)
		return o
	end
	function K.stats(id)
		if not tf2 then return K.statsTF3(id) end
		local e = legacy("getEntity", id)
		local j = e and e.itemsTransported
		local r = { frequency = e and e.frequency and e.frequency > 0 and C.round(1 / e.frequency) or nil, rate = e and e.rate, transportedLastYear = j and j._lastYear and j._lastYear._sum, transportedThisYear = j and j._sum }
		return r
	end
	function K.line(id, detail)
		local l = C.comp(id, "LINE")
		if not l then return nil end
		local stops = B.arr()
		for i, s in ipairs(l.stops) do stops[i] = { group = s.stationGroup, name = C.name(s.stationGroup), station = s.station, terminal = s.terminal, load = tf2 and s.loadMode or tostring(s.loadMode), maxWait = s.maxWaitingTime, loads = K.loadList and K.loadList(s) } end
		local vs = api.engine.system.transportVehicleSystem.getLineVehicles(id)
		local r = { id = id, name = C.name(id), stops = stops, vehicles = #vs }
		for k, v in pairs(K.stats(id) or {}) do r[k] = v end
		if detail then
			r.vehicleList = B.arr()
			for i, v in ipairs(vs) do r.vehicleList[i] = K.vehicle(v) end
		else
			local bad = 0
			for _, v in ipairs(vs) do local x = C.comp(v, "TRANSPORT_VEHICLE") if x and x.noPath then bad = bad + 1 end end
			if bad > 0 then r.noPath = bad end
		end
		return r
	end
	function K.problems()
		local o = B.arr()
		for _, p in pairs(api.engine.system.lineSystem.getProblemLines(C.player())) do
			if type(p) == "number" then o[#o + 1] = { line = p, name = C.name(p) }
			else o[#o + 1] = { line = p[1], name = C.name(p[1]), problem = tostring(p[2]) } end
		end
		return o
	end
	function K.summary()
		local ids = K.lineIds()
		local n = 0
		for _, id in ipairs(ids) do n = n + #api.engine.system.transportVehicleSystem.getLineVehicles(id) end
		local p = K.problems()
		return { lines = #ids, vehicles = n, problems = #p > 0 and p or nil }
	end

	local COLORS = { { .9, .2, .2 }, { .2, .6, .9 }, { .2, .75, .3 }, { .95, .7, .1 }, { .6, .3, .8 }, { .1, .75, .7 }, { .9, .45, .1 }, { .85, .4, .65 } }

	-- stops: 车站组 id 列表，或 {group=, station=, terminal=, load="all"/"any"/"available", maxWait=秒}
	local function makeLine(stops, old)
		local l = api.type.Line.new()
		local st = {}
		for i, s in ipairs(stops) do
			if type(s) == "number" then s = { group = s } end
			local g = s.group
			if not C.comp(g, "STATION_GROUP") then
				local sg = C.comp(g, "STATION") and api.engine.system.stationGroupSystem.getStationGroup(g)
				if not sg or sg < 0 then error("stop " .. i .. ": " .. tostring(g) .. " is not a station or station group", 0) end
				g = sg
			end
			local x = api.type.Line.Stop.new()
			x.stationGroup, x.station, x.terminal = g, s.station or 0, s.terminal or 0
			local lm = LOAD[s.load or "available"] or error("load must be available/any/all", 0)
			x.loadMode = tf2 and lm or api.type.Line.LoadMode[({ [0] = "LOAD_IF_AVAILABLE", "FULL_LOAD_ANY", "FULL_LOAD_ALL" })[lm]]
			x.minWaitingTime = s.minWait or 0
			x.maxWaitingTime = s.maxWait or 180
			st[i] = x
		end
		if #st < 2 then error("a line needs at least 2 stops", 0) end
		if not tf2 then l.customFilters = K.loadsTF3(st, stops) end
		if tf2 then for i, x in ipairs(st) do l.stops[i] = x end else l.stops = st end
		if tf2 then l.waitingTime = 180 end
		return l
	end

	function K.create(name, stops)
		local c = COLORS[(#K.lineIds() % #COLORS) + 1]
		local cmd = C.make.createLine(name, api.type.Vec3f.new(c[1], c[2], c[3]), C.player(), makeLine(stops))
		local ok, res, ents = C.send(cmd)
		if not ok then error("the game refused to create the line", 0) end
		local id = res.resultEntity or (ents and ents[1] and ents[1][1])
		B.sleep(3)
		return K.line(id)
	end

	-- ---------------- 买车
	function K.config(model, cargo, count)
		local mid = api.res.modelRep.find(model)
		if not mid or mid < 0 then error("unknown model " .. tostring(model), 0) end
		local md = api.res.modelRep.get(mid).metadata
		local y = C.time().year
		local av = md.availability
		if av and ((av.yearFrom ~= 0 and av.yearFrom > y) or (av.yearTo ~= 0 and av.yearTo <= y)) then error(model .. " is not sold in " .. y, 0) end
		local cfg = api.type.TransportVehicleConfig.new()
		local part = api.type.TransportVehiclePart.new()
		part.part.modelId = mid
		part.purchaseTime = B.onMain(function() return tf2 and math.floor(game.interface.getGameTime().time * 1000) or C.comp(C.world(), "GAME_TIME").gameTime end)
		local lc, auto = {}, {}
		for ci, comp in ipairs(md.transportVehicle.compartments) do
			local pick, isAuto = 0, 1
			if cargo then
				for i, x in ipairs(comp.loadConfigs) do
					for _, ce in ipairs(x.cargoEntries) do
						if (type(ce.type) == "number" and C.cargoKey(ce.type) or tostring(ce.type)) == cargo:upper() then pick, isAuto = i - 1, 0 end
					end
				end
			end
			lc[ci], auto[ci] = pick, isAuto
		end
		if tf2 then part.part.loadConfig = lc part.autoLoadConfig = auto else K.partTF3(part, lc, auto, cargo) end
		if tf2 then cfg.vehicles[1] = part cfg.vehicleGroups[1] = 1
		else cfg.vehicles, cfg.vehicleGroups, cfg.muFileNames = { part }, { 1 }, {} end
		return cfg, md
	end
	function K.depotFor(line, carrier)
		local best, bd
		local l = C.comp(line, "LINE")
		local g = C.comp(l.stops[1].stationGroup, "STATION_GROUP")
		local at = K.stationPos(g.stations[1])
		api.engine.system.vehicleDepotSystem.forEach(function(id)
			local d = C.comp(id, "VEHICLE_DEPOT")
			if C.mine(id) and K.depotCarrier(d) == (tonumber(tostring(carrier or 0)) or 0) then
				local con = api.engine.system.streetConnectorSystem.getConstructionEntityForDepot(id)
				local m = C.comp(con, "CONSTRUCTION").transf:cols(3)
				local dist = C.dist({ m.x, m.y }, at)
				if not bd or dist < bd then best, bd = id, dist end
			end
		end)
		return best
	end
	function K.stationPos(st)
		local con = api.engine.system.streetConnectorSystem.getConstructionEntityForStation(st)
		if con and con >= 0 then local m = C.comp(con, "CONSTRUCTION").transf:cols(3) return { m.x, m.y, m.z } end
		return K.stopPos(st)
	end

	-- 路边停靠点的位置：它挂的那条街道边的中点
	function K.stopPos(st)
		local s = C.comp(st, "STATION")
		local t = s and s.terminals[1]
		local eid = t and (t.vehicleNodeId and t.vehicleNodeId.entity)
		local e = eid and B.N.edge(eid)
		if e then return (B.N.at(e, 0.5)) end
		error("cannot locate station " .. tostring(st), 0)
	end
	-- 站里等着装车的货
	function K.waiting(st)
		local sys = api.engine.system.simCargoAtTerminalSystem
		local s = C.comp(st, "STATION")
		if not s.cargo or not sys then return nil end
		local n, seen = 0, {}
		for _, t in ipairs(s.terminals) do
			for _, e in ipairs(t.personEdges or {}) do
				local en = e.entity
				if en and not seen[en] then
					seen[en] = true
					-- 站里还没有过货时这个查询会抛异常，按 0 处理
					local ok, list = pcall(sys.getSimCargoAtTerminalForTransportNetwork, en)
					if ok and list then n = n + #list end
				end
			end
		end
		return n
	end

	function K.buy(a)
		local line = a.line
		local n = a.count or 1
		if n < 1 or n > 20 then error("count must be 1..20", 0) end
		local cfg, md = K.config(a.model, a.cargo)
		local depot = a.depot or (line and K.depotFor(line, md.transportVehicle.carrier))
		if not depot then error("no depot of yours for this carrier; build.depot first", 0) end
		local price = md.cost and md.cost.price or 0
		local bal = C.balance()
		if bal and price * n > bal then error(string.format("not enough money: %d x %.0f, have %.0f", n, price, bal), 0) end
		local out = B.arr()
		for i = 1, n do
			local ok, res = C.send(C.make.buyVehicle(C.player(), depot, cfg))
			if not ok then
				if i == 1 then error("the game refused the purchase", 0) end
				break
			end
			local id = res.resultVehicleEntity
			out[#out + 1] = id
			if line then
				local ok2 = C.send(C.make.setLine(id, line, a.stop or 0))
				if not ok2 then error("bought vehicle " .. id .. " but it cannot serve the line (no path or wrong type)", 0) end
			end
			-- 错开发车，免得首尾相连一起到站
			if i < n then B.sleep(a.gap or 5) end
		end
		return { vehicles = out, spent = bal and C.balance() and bal - C.balance(), depot = depot }
	end

	local RD, AS = { read = true }, { async = true }
	B.reg("lines", "我的线路：站点、车辆数、年运量", function() C.need() local o = B.arr() for i, id in ipairs(K.lineIds()) do o[i] = K.line(id) end return o end, { read = true, async = true })
	B.reg("line", "一条线路的详情，含每辆车", function(a) C.need() return K.line(a.id, true) or error("no such line", 0) end, { read = true, async = true })
	B.reg("line.create", "建线。stops=[站组id,...] 或 [{group,station,terminal,load:available|any|all,maxWait,cargo:[TF3 本站装的货种，不填自动推断]}]", function(a) C.free() return K.create(a.name or "line", a.stops or error("stops required", 0)) end, AS)
	B.reg("line.update", "改站点或装载方式（stops 写法同 line.create）", function(a)
		C.free()
		local ok = C.send(C.make.updateLine(a.id, makeLine(a.stops, a.id)))
		if not ok then error("the game refused the update", 0) end
		B.sleep(2)
		return K.line(a.id)
	end, AS)
	B.reg("line.delete", "删线（先卖掉或调走车辆）", function(a)
		C.free()
		if #api.engine.system.transportVehicleSystem.getLineVehicles(a.id) > 0 then error("line still has vehicles", 0) end
		return (C.send(C.make.deleteLine(a.id))) or error("the game refused", 0)
	end, AS)
	B.reg("line.problems", "游戏报告的线路问题", function() C.need() return K.problems() end, RD)
	B.reg("vehicle", "一辆车的状态", function(a) C.need() return K.vehicle(a.id) or error("no such vehicle", 0) end, RD)
	B.reg("vehicle.buy", "买车并上线。model=车型，line=线路id，count，cargo=固定货种（不填则自动配货）", function(a) C.free() return K.buy(a) end, AS)
	B.reg("vehicle.sell", "卖车。ids=[...]；在路上的车先回库再卖", function(a)
		C.free()
		local ids = a.ids or { a.id }
		local r = B.arr()
		for _, id in ipairs(ids) do
			local v = C.comp(id, "TRANSPORT_VEHICLE") or error("no such vehicle " .. tostring(id), 0)
			local cmd = v.depot >= 0 and v.state == 0 and C.make.sellVehicle(id) or C.make.sendToDepot(id, true)
			r[#r + 1] = { id = id, ok = (C.send(cmd)) }
		end
		return r
	end, AS)
	B.reg("vehicle.assign", "把车派到线路", function(a) C.free() return (C.send(C.make.setLine(a.id, a.line, a.stop or 0))) or error("cannot serve that line", 0) end, AS)
	B.reg("depots", "我的车库", function()
		C.need()
		local o = B.arr()
		api.engine.system.vehicleDepotSystem.forEach(function(id)
			if C.mine(id) then
				local con = api.engine.system.streetConnectorSystem.getConstructionEntityForDepot(id)
				o[#o + 1] = { id = id, construction = con, carrier = C.CARRIER_NAME[K.depotCarrier(C.comp(id, "VEHICLE_DEPOT"))], pos = C.xyz(C.comp(con, "CONSTRUCTION").transf:cols(3)) }
			end
		end)
		return o
	end, RD)
	B.reg("stations", "我的车站：站组、终端数、候车/候货", function()
		C.need()
		local o = B.arr()
		api.engine.system.stationSystem.forEach(function(id)
			if C.mine(id) then
				local s = C.comp(id, "STATION")
				local g = api.engine.system.stationGroupSystem.getStationGroup(id)
				local r = { id = id, group = g, name = C.name(g), cargo = K.isCargo(id, s), terminals = #s.terminals }
				if tf2 then
					-- game.interface.getEntity(车站) 在车站刚建好、模拟还没跑过时会让游戏原生崩溃，只用新接口
					r.pos = C.xyz(K.stationPos(id))
					r.waiting = K.waiting(id)
				else K.stationTF3(id, r) end
				o[#o + 1] = r
			end
		end)
		return o
	end, RD)
end
