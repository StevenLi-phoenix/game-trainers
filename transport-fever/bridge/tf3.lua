-- TF3 专用部分：开局/读档、世界数据、蓝图、街道类型、贷款、公司等级。
-- TF3 去掉了 game.interface，全部用 api.engine.util 的统计函数（和界面用的是同一批）。
return function(B)
	if B.game ~= "tf3" then return end
	local C, N, W, D, R, K, S = B.C, B.N, B.W, B.D, B.R, B.K, B.S
	local V = N.V
	local RD, AS = { read = true }, { async = true }

	local function gs(name) -- 游戏脚本的状态（公司等级、贷款等，界面上都有）
		local e = api.engine.system.gameScriptSystem.getEntityForGameScript(name)
		if not e or e < 0 then return nil end
		local c = C.comp(e, "GAME_SCRIPT")
		return c and c.state
	end
	local function each(comp) local o = {} for _, id in pairs(api.engine.getEntitiesWithComponent(C.T()[comp])) do o[#o + 1] = id end table.sort(o) return o end
	B.each = each

	-- ---------------- 会话
	function S.whereTF3()
		local ok, p = pcall(function() return app.getProgressMonitor() end)
		if ok and p and p:getProgress() > 0 and p:getProgress() < 1 then return "loading" end
		return "menu"
	end
	local SIZES = { [0] = { 16, 16 }, { 32, 32 }, { 44, 44 }, { 56, 56 }, { 64, 64 } }
	B.reg("session.new", "从主菜单开新局。size 0 微型/1 小/2 中/3 大/4 特大；climate=temperate/dry/tropical/subarctic；year 1900-2020；seed；params={选项键:从1开始的档位}（见 session.options）", function(a)
		if C.inGame() then error("already in a game; session.stop first", 0) end
		local cl = a.climate or "temperate"
		local eco = ({ temperate = "temperate", dry = "dry", tropical = "tropic", subarctic = "subarctic" })[cl] or error("unknown climate " .. cl, 0)
		local p = api.type.StartGameParams.new()
		local sz = SIZES[a.size or 1] or error("size must be 0..4", 0)
		p.numTiles = api.type.Vec2i.new(sz[1], sz[2])
		p.climateGenerator = "::/climates/" .. cl .. "/" .. cl .. ".clima"
		p.terrainGenerator = "::/climates/" .. cl .. "/" .. cl .. ".gen"
		p.economy = "::/economy/" .. eco .. ".eco"
		p.seed = tostring(a.seed or "tfctl1")
		p.startDate = api.type.Date.new(a.year or 1900, 1, 1)
		p.startTimeOfDaySeconds = 9 * 3600
		p.startCloudCoverage = 0
		p.isMapEditor = false
		p.generateTowns, p.generateIndustries, p.generateAssets = true, true, true
		local mp = S.defaultParams()
		mp["guideSystemConfig.tutorial"] = 1 -- 关闭教程
		for k, v in pairs(a.params or {}) do if mp[k] == nil then error("unknown option " .. k .. " (see session.options)", 0) end mp[k] = v end
		p.modParams = { [""] = mp }
		p.mods = a.mods or {}
		B.ev("session", { what = "new", args = a })
		B.outside(function() app.startGame(p) end)
		return { starting = true, seed = p.seed }
	end)
	function S.defaultParams()
		local id = api.type.mod.ModId.new()
		id.name = ""
		local o = {}
		for _, sp in ipairs(app.getUserProfile():getModRep():getModDesc(id).params) do o[sp.key] = sp.defaultIndex end
		return o
	end
	B.reg("session.options", "开局选项：键、默认档位、可选值", function()
		local id = api.type.mod.ModId.new()
		id.name = ""
		local o, seen = B.arr(), {}
		for _, sp in ipairs(app.getUserProfile():getModRep():getModDesc(id).params) do
			if not seen[sp.key] then
				seen[sp.key] = true
				local vs = B.arr()
				for i, v in ipairs(sp.values) do vs[i] = tostring(v):gsub("^.*|>", "") end
				o[#o + 1] = { key = sp.key, default = sp.defaultIndex, values = vs }
			end
		end
		return o
	end, RD)
	B.reg("session.saves", "存档列表", function()
		local o = B.arr()
		for _, s in ipairs(app.findAllSavegames(app.SaveGameNamespace.getSavegame())) do o[#o + 1] = { name = s.saveName, time = s.timestamp } end
		return o
	end, RD)
	function S.loadTF3(name)
		for _, s in ipairs(app.findAllSavegames(app.SaveGameNamespace.getSavegame())) do
			if s.saveName == name then
				local id = api.type.SavegameId.new()
				id.path, id.saveGameName, id.saveGameNamespace = s.path, name, app.SaveGameNamespace.getSavegame()
				B.outside(function() app.loadGame(id, false) end)
				return
			end
		end
		error("no such save: " .. name, 0)
	end
	B.reg("session.save", "存档（名字自动加 tfctl_ 前缀，不会盖掉玩家自己的存档）", function(a)
		C.need()
		local name = tostring(a.name or "main"):gsub("[^%w_%-]", "_")
		if name:sub(1, 6) ~= "tfctl_" then name = "tfctl_" .. name end
		B.await(function(done) app.saveGame(name, function() done(true) end, false) end, 120, "save")
		B.ev("session", { what = "save", name = name })
		return { saved = name }
	end, AS)
	B.reg("session.stop", "结束对局回主菜单（不存盘）", function()
		C.need()
		B.outside(function() app.stopGame() end)
		return { stopping = true }
	end)

	-- ---------------- 世界
	local function conPos(con) local m = C.comp(con, "CONSTRUCTION").transf:cols(3) return { m.x, m.y, m.z } end
	local U = function() return api.engine.util end

	function W.industries()
		local out = B.arr()
		for _, id in ipairs(each("INDUSTRY")) do
			local c = C.comp(id, "INDUSTRY")
			local con = c.construction
			local sl = c.stockList
			local cc = C.comp(con, "CONSTRUCTION")
			local io = U().stock.getInputsOutputsFromRules(sl)
			local e = {
				-- 建筑实体会因为升级、拆模块而换编号，工业实体的编号才稳定
				id = id, construction = con, stock = sl, name = C.name(id) or C.name(con), type = tostring(cc.fileName):match("([^/]+)%.con$") or tostring(cc.fileName):match("([^/]+)$"),
				pos = C.xyz(conPos(con)), level = c.level, ["in"] = {}, out = {},
				rating = C.round(U().stock.getProductionRating(sl) or 0, 2),
			}
			local ship, prod = 0, 0
			for _, k in ipairs(io[1]) do e["in"][C.cargoKey(k)] = { max = U().stock.getCargoMaxConsumptionPerYear(sl, k), delivered = U().stock.getCargoTypeDeliveredPerYear(sl, k) } end
			for _, k in ipairs(io[2]) do
				local m = U().stock.getCargoMaxProductionPerYear(sl, k)
				local p, s = U().stock.getCargoProducedPerYear(sl, k), U().stock.getCargoTypeShippedPerYear(sl, k)
				e.out[C.cargoKey(k)] = { max = m, produced = p, shipped = s }
				prod, ship = prod + p, ship + s
			end
			e.production, e.shippedLastYear = prod, ship
			-- 没有原料的产地按最大产量估
			if not next(e["in"]) then local best = 0 for _, x in pairs(e.out) do best = math.max(best, x.max or 0) end e.production = best end
			out[#out + 1] = e
		end
		return out
	end
	function W.towns()
		local out = B.arr()
		local growth = gs("::/game_mechanics/towns/town.gs") or {}
		for _, id in ipairs(each("TOWN")) do
			local t = C.comp(id, "TOWN")
			local caps = U().town.getTownCapacityUsage(id)
			local needs = B.arr()
			for lu, list in ipairs(t.cargoNeeds) do
				for _, x in ipairs(list) do needs[#needs + 1] = { cargo = C.cargoKey(x[1]), district = ({ "residential", "commercial", "industrial" })[lu] } end
			end
			local stock = U().town.getTownStockCargo(id)
			for _, n in ipairs(needs) do local s = stock and stock[C.cargoId(n.cargo)] if s then n.supply, n.limit = s[1], s[2] end end
			local c = U().town.getTownDistrictCenter(id, 0)
			local g = growth.townState and growth.townState[id]
			out[#out + 1] = { id = id, name = C.name(id), pos = C.xyz(c), needs = needs, level = g and g.level, experience = g and g.experience }
		end
		return out
	end
	-- 游戏的财务表按日历年分列；类别编号：2 建设 3 购车 4 运营 5 收入
	function W.finance()
		local cfg = api.type.ChartConfig.new()
		cfg.interval, cfg.count, cfg.minCount = api.util.getDefaultYearDuration(), 2, 1
		local t = U().finance.computeFinanceTable(C.player(), cfg)
		local n = #t.total
		local function col(i)
			local r = { year = t.header[i], income = 0, running = 0, construction = 0, vehicles = 0, interest = t.interest[i], loans = (t.loanBorrowing[i] or 0) + (t.loanRepayment[i] or 0) }
			local name = { [2] = "construction", [3] = "vehicles", [4] = "running", [5] = "income" }
			local function add(k, v) local f = name[t:unfoldKey(k)[1]] if f then r[f] = r[f] + (v[i] or 0) end end
			t:foreach_carrier(function(_, rows) for k, v in pairs(rows) do add(k, v) end end)
			t:foreach_investment(add)
			r.net = t.total[i]
			-- 分项加起来应当等于净额；对不上的部分单列出来，不让它悄悄消失
			local rest = r.net - r.income - r.running - r.construction - r.vehicles - r.interest
			if math.abs(rest) > 1 then r.other = rest end
			return r
		end
		return { balance = C.money().balance, loan = t.loan[n], calendar = true, last12m = col(n), prev12m = n > 1 and col(n - 1) or nil }
	end
	function W.company()
		local st = gs("::game_mechanics/company/company_progression.gs") or gs("::/game_mechanics/company/company_progression.gs")
		local c = st and st.companyState and st.companyState[C.player()]
		return c and { level = c.level, potentialLevel = c.potentialLevel, experience = c.experience } or nil
	end
	B.reg("company", "公司等级：经验 = 世界人口历史最高值；等级 15 是上限", function() C.need() return W.company() or {} end, RD)
	B.reg("company.levelup", "把已达到的公司等级领掉（界面上的升级按钮）", function(a)
		C.need()
		local c = W.company() or error("no company state", 0)
		if (c.potentialLevel or 0) <= c.level then error("no level to claim: level " .. c.level, 0) end
		C.send(C.make.sendScriptEvent("", "Companies", "applyLevel", { level = c.level + 1 }))
		B.sleep(5)
		return W.company()
	end, AS)

	-- ---------------- 贷款：只能选游戏开出的那几笔，不能自报金额
	-- 剩余本金：每月等额还本，按已还月数扣
	local function owed(x)
		local months = math.floor(x.duration / api.util.getDefaultMonthDuration() + 0.5)
		return x.amount - (x.timesPaid or 0) * math.floor(x.amount / months)
	end
	local function loans() return gs("::/game_mechanics/finance/loan.gs") or error("no loan state", 0) end
	B.reg("loans", "可借的贷款和已借的贷款", function()
		C.need()
		local l = loans()
		local function f(x) return { type = x.type, amount = x.amount, percent = x.percentage and x.percentage * 100, years = x.duration and C.round(x.duration / api.util.getDefaultYearDuration(), 1), id = x.id, left = x.id and x.amount and owed(x) or nil, cooldownUntil = x.cooldownUntil } end
		local o = { available = B.arr(), obtained = B.arr() }
		for i, x in ipairs(l.availableLoans or {}) do o.available[i] = f(x) end
		for i, x in ipairs(l.obtainedLoans or {}) do o.obtained[i] = f(x) end
		return o
	end, RD)
	B.reg("loan.take", "借 loans 里列出的一笔，type=Small/Medium/Large/ExtraLarge", function(a)
		C.need()
		local l = loans()
		if #(l.obtainedLoans or {}) >= 4 then error("at most 4 loans", 0) end
		for _, x in ipairs(l.availableLoans) do
			if x.type == a.type then
				if not x.amount then error("that loan is on cooldown", 0) end
				C.send(C.make.sendScriptEvent("", "Loan", "Obtain", { x, x }))
				B.sleep(5)
				return { taken = x.amount, balance = C.balance() }
			end
		end
		error("no such loan type: " .. tostring(a.type), 0)
	end, AS)
	B.reg("loan.repay", "提前还清一笔，id 见 loans", function(a)
		C.need()
		for _, x in ipairs(loans().obtainedLoans or {}) do
			if x.id == a.id then
				-- 界面在现金不够时禁用还款按钮，脚本事件自己不检查
				if owed(x) > C.balance() then error("not enough cash: " .. owed(x) .. " to repay, balance " .. C.balance(), 0) end
				C.send(C.make.sendScriptEvent("", "Loan", "Repay", { nil, x }))
				B.sleep(5)
				return { balance = C.balance() }
			end
		end
		error("no such loan id", 0)
	end, AS)

	-- ---------------- 车型
	-- 车型目录很大（含所有年代），静态部分只算一次
	local catalog
	local function loadCatalog()
		if catalog then return catalog end
		catalog = {}
		for id, nm in pairs(api.res.modelRep.getAll()) do
			nm = tostring(nm)
			if nm:find("/vehicle/", 1, true) or nm:find("^vehicle/") then
				local md = api.res.modelRep.get(id).metadata
				local tv = md.transportVehicle
				if tv then catalog[#catalog + 1] = { id = id, name = nm, md = md, tv = tv } end
			end
		end
		table.sort(catalog, function(a, b) return a.name < b.name end)
		return catalog
	end
	function K.capsTF3(tv)
		local caps = {}
		for _, comp in ipairs(tv.compartments) do
			local here = {}
			for _, lc in ipairs(comp.loadConfigs) do
				for _, ct in pairs(U().vehicle.getAllCargoForCargoTypeSet(lc.cargoEntry.cargoTypeSet)) do
					local k = C.cargoKey(ct)
					here[k] = math.max(here[k] or 0, lc.cargoEntry.capacity)
				end
			end
			for k, n in pairs(here) do caps[k] = (caps[k] or 0) + n end
		end
		return caps
	end
	function W.models(carrier, cargo, all)
		local out = B.arr()
		local want = carrier and api.type["enum"].Carrier[carrier:upper()]
		local ck = cargo and tostring(cargo):upper()
		if ck then C.cargoId(ck) end
		local y = C.time().year
		for _, m in ipairs(loadCatalog()) do
			local av = m.md.availability
			local live = not av or ((av.yearFrom == 0 or av.yearFrom <= y) and (av.yearTo == 0 or av.yearTo > y))
			if (live or all) and (not want or m.tv.carrier == want) then
				local caps = K.capsTF3(m.tv)
				if not ck or caps[ck] then
					local mv = m.md.landVehicle or m.md.waterVehicle or m.md.airVehicle
					local part = api.type.TransportVehiclePart.new()
					part.part.modelId = m.id
					local price = U().vehicle.getPartPrice(part)
					out[#out + 1] = {
						model = m.name, name = m.md.description and m.md.description.name, carrier = tostring(m.tv.carrier), price = price,
						running = m.md.maintenance and m.md.maintenance.runningCosts and m.md.maintenance.runningCosts > 0 and m.md.maintenance.runningCosts or price and math.floor(price / 6) or nil,
						kmh = mv and mv.topSpeed and C.round(mv.topSpeed * 3.6), weight = mv and mv.weightEmpty, payload = mv and mv.weightMaxPayload,
						caps = ck and caps[ck] or caps, load = m.tv.loadSpeed, years = av and (av.yearFrom .. "-" .. av.yearTo) or nil,
					}
				end
			end
		end
		return out
	end

	-- ---------------- 线路与车辆
	function K.stationTF3(id, r)
		r.pos = C.xyz(K.stationPos(id))
		local u = U().station.calculateStationUsage(id)
		r.waiting, r.overflow = u.totalUsed, u.overflow > 0 and u.overflow or nil
		-- 实际覆盖到的工业和城市
		local seen, o = {}, B.arr()
		for _, e in ipairs(api.engine.system.catchmentAreaSystem.getStationCatchables(id, r.cargo)) do
			local tb = C.comp(e, "TOWN_BUILDING")
			local k = tb and tb.town or C.comp(e, "INDUSTRY") and e or nil
			if k and not seen[k] then seen[k] = true o[#o + 1] = k end
		end
		r.covers = o
		if not r.cargo then r.people = D.people(id) end
	end
	function K.statsTF3(id)
		local lb, L = C.comp(id, "LOG_BOOK"), U().logbook
		local r = {}
		if lb then
			local got = {}
			for name in pairs(lb.name2log) do got[name] = true end
			for name in pairs(got) do local v = L.getLogValuePerYear(id, name) if v and v ~= 0 then r[name] = v end end
		end
		local n = #api.engine.system.simPersonSystem.getSimPersonsForLine(id)
		if n > 0 then r.riders = n end
		return r
	end
	function K.partTF3(part, lc, auto, cargo)
		local cs, au = {}, {}
		for i = 1, #lc do
			local c = api.type.LoadConfig.new()
			c.loadConfigIndex = lc[i]
			if cargo then c.cargoTypeId = C.cargoId(cargo) end
			cs[i], au[i] = c, auto[i] == 1
		end
		part.part.compartment2loadConfig = cs
		part.part.reversed = false
		part.autoLoadConfig = au
	end

	-- ---------------- 覆盖范围
	-- 车站辐射半径 175 米，圆心在出入口附近（离建筑原点约 15 米）。工业的每种货有自己的库存点，
	-- 场地大的工业从一头到另一头能差几十米，所以按库存点而不是工业中心来判断。
	function D.coverTF3(id, cargo)
		local i = C.comp(id, "INDUSTRY")
		local ck = cargo and tostring(cargo):upper()
		if i then
			local all, hit = {}, {}
			for _, s in ipairs(C.comp(i.stockList, "STOCK_LIST").stocks) do
				local p = V.of(s.position)
				all[#all + 1] = p
				if ck and C.cargoKey(s.cargoType) == ck then hit[#hit + 1] = p end
			end
			return #hit > 0 and hit or all
		end
		if C.comp(id, "TOWN") and ck and ck ~= "PASSENGERS" then
			-- 送货要到需要这种货的街区
			for lu, list in ipairs(C.comp(id, "TOWN").cargoNeeds) do
				for _, x in ipairs(list) do
					if C.cargoKey(x[1]) == ck then local c = U().town.getTownDistrictCenter(id, lu - 1) return { { c.x, c.y, c.z } } end
				end
			end
		end
	end
	-- 客运站：只覆盖住宅就没有人出行，要同时够到住宅和商业、就业。按各自占全城的比例加权，返回 0–3
	function D.paxScore(town)
		local list, tot = {}, { 0, 0, 0 }
		for _, e in ipairs(api.engine.system.townBuildingSystem.getTown2BuildingMap()[town] or {}) do
			local pc, bv = C.comp(e, "PERSON_CAPACITY"), C.comp(e, "BOUNDING_VOLUME")
			local lu = pc and tonumber(tostring(pc.type))
			if lu and lu <= 2 and bv then
				local a, b = bv.bbox.min, bv.bbox.max
				list[#list + 1] = { (a.x + b.x) / 2, (a.y + b.y) / 2, lu = lu + 1, cap = pc.capacity }
				tot[lu + 1] = tot[lu + 1] + pc.capacity
			end
		end
		return function(at)
			local got = { 0, 0, 0 }
			for _, b in ipairs(list) do if C.dist(at, b) < 165 then got[b.lu] = got[b.lu] + b.cap end end
			local r, w = tot[1] > 0 and got[1] / tot[1] or 0, (got[2] + got[3]) / math.max(1, tot[2] + tot[3])
			return r + w + math.min(r, w)
		end
	end
	function D.people(station)
		local n = { 0, 0, 0 }
		for _, e in ipairs(api.engine.system.catchmentAreaSystem.getStationCatchables(station, false)) do
			local pc = C.comp(e, "PERSON_CAPACITY")
			local lu = pc and tonumber(tostring(pc.type))
			if lu and lu <= 2 then n[lu + 1] = n[lu + 1] + pc.capacity end
		end
		return { homes = n[1], shops = n[2], jobs = n[3] }
	end
	function D.covers(station, near)
		local want = C.comp(near, "INDUSTRY") and C.comp(near, "INDUSTRY").stockList or near
		for _, e in ipairs(api.engine.system.catchmentAreaSystem.getStationCatchables(station, C.comp(station, "STATION").cargo)) do
			if e == want or e == near then return true end
			local tb = C.comp(e, "TOWN_BUILDING")
			if tb and tb.town == near then return true end
		end
		return false
	end

	-- ---------------- 每站装什么
	-- TF3 的站点配置 stopConfig.load 是按货种的开关，空表等于什么都不装；界面建线时会自动推断。
	-- 推断规则和界面的 line_util.autoLoadConfig 一致：本站产出且线上另一站要的货；没有真产地时由仓库供货，
	-- 没有真用户时送进仓库；中途站保留还没到终点的货；两端都是客站就装乘客。
	local function groupIO(g)
		local io = { inp = {}, out = {}, winp = {}, wout = {}, pax = false }
		local T = api.type.enum.StockListType
		for _, st in ipairs(C.comp(g, "STATION_GROUP").stations) do
			if U().station.isStationOfType(st, false) then io.pax = true end
			for _, e in ipairs(api.engine.system.catchmentAreaSystem.getStationCatchables(st, true)) do
				local sl = C.comp(e, "STOCK_LIST")
				for i, k in ipairs(sl and sl.stocks or {}) do
					for _, c in ipairs(U().stock.getStockCargoTypes(e, i - 1)) do
						if k.type == T.InputStock then io.inp[c] = true elseif k.type == T.OutputStock then io.out[c] = true
						else io.winp[c], io.wout[c] = true, true end
					end
				end
			end
		end
		return io
	end
	local function paxId()
		for id in pairs(api.res.cargoTypeRep.getAll(true)) do if C.cargoKey(id) == "PASSENGERS" then return id end end
	end
	function K.loadsTF3(st, spec)
		local ios, loads, custom, n = {}, {}, false, #st
		for i, x in ipairs(st) do ios[i], loads[i] = groupIO(x.stationGroup), {} end
		local real, need = {}, {}
		for _, io in ipairs(ios) do for c in pairs(io.out) do real[c] = true end for c in pairs(io.inp) do need[c] = true end end
		local function gives(i, c) return ios[i].out[c] or (ios[i].wout[c] and need[c] and not real[c]) end
		local function takes(i, c) return ios[i].inp[c] or (ios[i].winp[c] and real[c] and not need[c]) end
		for i = 1, n do
			local all = {}
			for c in pairs(ios[i].out) do all[c] = true end
			for c in pairs(ios[i].wout) do all[c] = true end
			for c in pairs(all) do
				if gives(i, c) then
					local dest
					for off = 1, n - 1 do local j = (i - 1 + off) % n + 1 if takes(j, c) then dest = off break end end
					for off = 0, (dest or 0) - 1 do loads[(i - 1 + off) % n + 1][c] = true end
				end
			end
		end
		local pax, stopsP = paxId(), 0
		for _, io in ipairs(ios) do if io.pax then stopsP = stopsP + 1 end end
		if stopsP >= 2 then for i, io in ipairs(ios) do if io.pax then loads[i][pax] = true end end end
		for i, s in ipairs(spec) do
			if type(s) == "table" and s.cargo then
				custom, loads[i] = true, {}
				for _, k in ipairs(type(s.cargo) == "table" and s.cargo or { s.cargo }) do
					local hit
					for id in pairs(api.res.cargoTypeRep.getAll(true)) do if C.cargoKey(id) == tostring(k):upper() then hit = id end end
					loads[i][hit or error("unknown cargo " .. tostring(k), 0)] = true
				end
			end
		end
		local any = false
		for i, x in ipairs(st) do
			local cfg, ld, mx = api.type.Line.StopConfig.new(), {}, {}
			for id in pairs(api.res.cargoTypeRep.getAll(true)) do ld[id + 1], mx[id + 1] = loads[i][id] or false, 1 any = any or loads[i][id] end
			cfg.load, cfg.maxLoad, cfg.forceUnload = ld, mx, false
			x.stopConfig = cfg
		end
		if not any then error("nothing can be carried on this line: no stop covers a producer whose goods another stop accepts", 0) end
		return custom
	end
	function K.loadList(s)
		local o = B.arr()
		for i, v in ipairs(s.stopConfig.load) do if v then o[#o + 1] = C.cargoKey(i - 1) end end
		return o
	end

	-- ---------------- 线路诊断：界面上线路旁边的感叹号
	local ISSUE = { [0] = "line_cargo_config", "nowhere_to_load", "nowhere_to_unload", "no_vehicle_for_cargo", "vehicle_useless", "fixed_cargo_blocks_unload" }
	function K.problems()
		local o = B.arr()
		for _, p in pairs(U().line.getLineProblems()) do o[#o + 1] = { line = p[1], name = C.name(p[1]), problem = "no_path" } end
		for line, list in pairs(U().line.getLinesIssues(C.player(), true)) do
			for _, x in ipairs(list) do
				local at = B.arr()
				for _, i in ipairs(x.stopIndices or {}) do at[#at + 1] = i end
				o[#o + 1] = { line = line, name = C.name(line), problem = ISSUE[tonumber(tostring(x.type))] or tostring(x.type), stops = #at > 0 and at or nil }
			end
		end
		return o
	end

	-- ---------------- 位置与障碍
	function D.positionTF3(id)
		if C.comp(id, "TOWN") then local c = U().town.getTownDistrictCenter(id, 0) return { c.x, c.y, c.z } end
		if C.comp(id, "INDUSTRY") then return conPos(C.comp(id, "INDUSTRY").construction) end
		if C.comp(id, "STATION_GROUP") then return K.stationPos(C.comp(id, "STATION_GROUP").stations[1]) end
		if C.comp(id, "STATION") then return K.stationPos(id) end
	end
	function R.obstaclesTF3(mid, rad, margin)
		local out = {}
		for _, id in pairs(U().octree.findEntitiesInCircle(api.type.Vec2f.new(mid[1], mid[2]), rad, C.T().CONSTRUCTION)) do
			local c = C.comp(id, "CONSTRUCTION")
			if c then local m = c.transf:cols(3) out[#out + 1] = { m.x, m.y, (#c.industries > 0) and margin or 35 } end
		end
		return out
	end
end
