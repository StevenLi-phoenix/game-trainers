-- 世界状态：城市、工业、车站、车型、财务。只返回玩家在界面上看得到的内容。
return function(B)
	local C = B.C
	local tf2 = B.game == "tf2"
	local W = {}
	B.W = W

	local function sum(t) return t and t._lastYear and t._lastYear._sum or 0 end
	local function byCargo(t)
		local o = {}
		for k, v in pairs(t and t._lastYear or {}) do if k ~= "_sum" and v ~= 0 then o[k] = v end end
		return next(o) and o or nil
	end

	if tf2 then
		local gi = setmetatable({}, { __index = function(_, k) return game.interface[k] end })
		function W.industries()
			local out = B.arr()
			for _, e in pairs(gi.getEntities({ pos = { 0, 0 }, radius = 1e6 }, { type = "SIM_BUILDING", includeData = true })) do
				local con = gi.getEntity(e.stockList)
				if con and con.fileName then
					out[#out + 1] = {
						id = e.stockList, sim = e.id, name = e.name, type = con.fileName:match("([^/]+)%.con$"), pos = C.xyz(e.position), level = e.level + 1,
						production = gi.getIndustryProduction(e.stockList), limit = gi.getIndustryProductionLimit(e.stockList),
						rating = C.round(gi.getIndustryTransportRating(e.stockList) or 0, 2),
						producedLastYear = sum(e.itemsProduced), shippedLastYear = sum(e.itemsShipped), consumedLastYear = byCargo(e.itemsConsumed),
					}
				end
			end
			table.sort(out, function(a, b) return a.id < b.id end)
			return out
		end
		function W.towns()
			local out = B.arr()
			for _, id in ipairs(gi.getTowns()) do
				local e = gi.getEntity(id)
				local caps = gi.getTownCapacities(id)
				local sl = gi.getTownCargoSupplyAndLimit(id)
				local needs = B.arr()
				for k, v in pairs(sl or {}) do needs[#needs + 1] = { cargo = tostring(k), supply = v[1], limit = v[2] } end
				local reach = gi.getTownReachability(id)
				out[#out + 1] = {
					id = id, name = e.name, pos = C.xyz(e.position), size = caps and { residential = caps[1], commercial = caps[2], industrial = caps[3] } or nil,
					needs = needs, reach = reach and { private = reach[1], public = reach[2] } or nil, lineUse = e.useLinesPercentage,
				}
			end
			table.sort(out, function(a, b) return a.id < b.id end)
			return out
		end
		-- 收支按时间窗统计；一年的长度跟着日历速度走
		function W.finance()
			local m = C.money()
			local t = math.floor(gi.getGameTime().time * 1000)
			local year = math.floor(gi.getMillisPerDay() * 365.25)
			local function win(from, to)
				local j = gi.getPlayerJournal(math.max(0, from), to, false)
				return { net = j._sum - j.loan, income = j.income._sum, running = j.maintenance._sum, construction = j.construction._sum, vehicles = j.acquisition._sum, interest = j.interest }
			end
			local r = { balance = m.balance, loan = m.loan, last12m = win(t - year, t + 1) }
			if t > year then r.prev12m = win(t - 2 * year, t - year) end
			return r
		end
	end

	-- ---------------- 车型
	function W.models(carrier, cargo, all)
		local out = B.arr()
		local want = carrier and C.CARRIER[carrier:upper()]
		local ck = cargo and C.cargoId(cargo)
		local y = C.time().year
		for _, name in pairs(api.res.modelRep.getAll()) do
			name = tostring(name)
			if name:find("vehicle/") then
				local id = api.res.modelRep.find(name)
				local md = id and id >= 0 and api.res.modelRep.get(id).metadata
				local tv = md and md.transportVehicle
				if tv and tv.carrier and (not want or tv.carrier == want) then
					local av = md.availability
					local live = not av or ((av.yearFrom == 0 or av.yearFrom <= y) and (av.yearTo == 0 or av.yearTo > y))
					if live or all then
						local caps, best = {}, 0
						for _, comp in ipairs(tv.compartments) do
							for _, lc in ipairs(comp.loadConfigs) do
								local here = {}
								for _, ce in ipairs(lc.cargoEntries) do
									local k = type(ce.type) == "number" and C.cargoKey(ce.type) or tostring(ce.type)
									here[k] = (here[k] or 0) + ce.capacity
								end
								for k, n in pairs(here) do caps[k] = math.max(caps[k] or 0, n) best = math.max(best, n) end
							end
						end
						if not ck or caps[C.cargoKey(ck)] then
							local rv = md.roadVehicle or md.railVehicle or md.waterVehicle or md.airVehicle
							local eng = rv and rv.engine
							out[#out + 1] = {
								model = name, name = md.description and md.description.name, carrier = C.CARRIER_NAME[tv.carrier],
								price = md.cost and md.cost.price, running = md.maintenance and md.maintenance.runningCosts,
								kmh = rv and rv.topSpeed and C.round(rv.topSpeed * 3.6), power = eng and eng.power, effort = eng and eng.tractiveEffort, weight = rv and rv.weight,
								caps = cargo and caps[C.cargoKey(ck)] or caps, load = tv.loadSpeed,
								years = av and (av.yearFrom .. "-" .. av.yearTo) or nil,
							}
						end
					end
				end
			end
		end
		table.sort(out, function(a, b) return a.model < b.model end)
		return out
	end

	local RD = { read = true }
	B.reg("state", "总览：日期、资金、城市/工业/线路/车辆数量、问题提示", function()
		if not C.inGame() then return { where = B.S.where() } end
		local t, f = C.time(), W.finance()
		local r = { where = "game", date = t.date, speed = t.speed, msPerDay = t.msPerDay, yearSeconds = t.yearSeconds, balance = f.balance, loan = f.loan, finance = f }
		if B.K then r.lines = B.K.summary() end
		if W.company then r.company = W.company() end
		return r
	end, RD)
	B.reg("towns", "城市列表：人口容量、货物需求、可达性", function() C.need() return W.towns() end, RD)
	B.reg("industries", "工业列表：类型、位置、产量、运出量、运输评级", function() C.need() return W.industries() end, RD)
	B.reg("finance", "资金、贷款、本年和上年收支", function() C.need() return W.finance() end, RD)
	B.reg("models", "当前年份能买的车型。carrier=road/rail/tram/air/water，cargo=货物键，all=true 含已停产", function(a) C.need() return W.models(a.carrier, a.cargo, a.all) end, RD)
	B.reg("cargos", "货物类型", function() C.need() local o = B.arr() for _, c in pairs(C.cargos().byId) do o[#o + 1] = c end table.sort(o, function(a, b) return a.id < b.id end) return o end, RD)
end
