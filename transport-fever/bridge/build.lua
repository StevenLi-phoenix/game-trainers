-- 建造：路边找位置放车站/车库并接到路网，路边停靠点，修路，拆除。
-- 全部走游戏的提案校验（费用、碰撞、坡度），和玩家在建造菜单里拖蓝图是同一套判定；不忽略任何错误。
return function(B)
	local C, N = B.C, B.N
	local V = N.V
	local tf2 = B.game == "tf2"
	local D = {}
	B.D = D

	-- 以 pos 为原点、本地 +y 指向 n 的变换矩阵（列向量排列）
	local function transf(pos, n)
		local c, s = n[2], -n[1] -- 本地 y 轴 = (-sin, cos)
		return api.type.Mat4f.new(
			api.type.Vec4f.new(c, s, 0, 0), api.type.Vec4f.new(-s, c, 0, 0),
			api.type.Vec4f.new(0, 0, 1, 0), api.type.Vec4f.new(pos[1], pos[2], pos[3], 1))
	end
	D.transf = transf

	-- ---------------- 蓝图：文件名、参数、入口在本地坐标里离原点多远
	-- 模块价格取自游戏资源库；车站造价由它决定，不接受调用者传价格
	local function module(name)
		local id = api.res.moduleRep.find(name)
		if not id or id < 0 then error("module not found: " .. name, 0) end
		local m = api.res.moduleRep.get(id)
		if not tf2 then
			-- TF3 的描述本来就是纯表，价格也在 metadata 里
			local function copy(v) if type(v) ~= "table" then return v end local o = {} for k, x in pairs(v) do o[k] = copy(x) end return o end
			return { name = name, variant = 0, metadata = copy(m.metadata), updateScript = { fileName = m.updateScript.fileName, params = copy(m.updateScript.params) } }, m
		end
		local md = { price = m.cost.price, bulldozePrice = 0 }
		local out = { name = name, variant = 0, metadata = md }
		-- params 会被转成 C++ 的值：里面混进 userdata 会让游戏原生崩溃，只放纯表
		local fn = m.updateScript and m.updateScript.fileName
		if type(fn) == "string" and fn ~= "" then
			local ps = {}
			if type(m.updateScript.params) == "table" then for k, v in pairs(m.updateScript.params) do if type(v) ~= "userdata" then ps[k] = v end end end
			out.updateScript = { fileName = fn, params = ps }
		end
		return out, m
	end
	-- 防线：提交前确认参数里没有 userdata 和函数
	local function pure(v, path)
		local t = type(v)
		if t == "table" then for k, x in pairs(v) do pure(x, path .. "." .. tostring(k)) end
		elseif t == "userdata" or t == "function" then error("construction params contain " .. t .. " at " .. path, 0) end
	end
	D.module = module

	local BP = {}
	D.BP = BP
	if tf2 then
		local mangle = function(i, j, v) return 200000 * (j + 100) + 100 * (i + 100) + v end
		local function terminal(cargo)
			return function(o, year)
				local mods = {}
				local name = cargo and "station/street/cargo_platform.module" or "station/street/passenger_platform.module"
				local v = cargo and 1 or 0
				local len = o.length or (year < 1950 and 0 or 1)
				local function put(i, j) local m = module(name) if cargo then m.metadata.cargo = true else m.metadata.passenger = true end mods[mangle(i, j - math.floor(len / 2), v)] = m end
				for i = -1, -(o.left or 1), -1 do for j = 0, len do put(i, j) end end
				for i = 0, (o.right or 1) - 1 do for j = 0, len do put(i, j) end end
				mods[mangle(55, 0, 3)] = module("station/street/entrance_exit.module")
				return { modules = mods, tramTrack = 0, templateIndex = cargo and 3 or 0, platL = o.left or 1, platR = o.right or 1, length = len, length2 = len }
			end
		end
		BP.truck_station = { file = "station/street/modular_terminal.con", params = terminal(true), depth = 45, half = 30 }
		BP.bus_station = { file = "station/street/modular_terminal.con", params = terminal(false), depth = 45, half = 30 }
		BP.road_depot = { file = "depot/road_depot_era_a.con", params = function() return {} end, depth = 31, half = 18, radius = 700, gap = 18 }
	end

	if not tf2 then
		local mangle = function(i, j, v) return 200000 * (j + 100) + 100 * (i + 100) + v end
		local dir = "::/stations/street/modular_street_station/"
		-- special：nil 通用站台；liquid/bulk/flatbed/goods 专用站台，贵一倍但装卸更快
		local function terminal(cargo)
			return function(o, y)
				local name = "passenger_platform"
				if cargo then name = "cargo_platform" .. (o.special and ("_" .. o.special) or "") end
				if y <= 1940 then name = name .. "_era_a" end
				local mods = {}
				local n = o.platforms or 2
				local v = cargo and 1 or 0
				for _, i in ipairs(({ [1] = { 0 }, [2] = { 0, -1 }, [4] = { 0, 1, -1, -2 } })[n] or error("platforms must be 1, 2 or 4", 0)) do
					for j = 0, 1 do mods[mangle(i, j, v)] = module(dir .. name .. ".module") end
				end
				mods[mangle(55, 0, 3)] = module(dir .. "entrance_exit.module")
				return { modules = mods, templateIndex = cargo and 3 or 0, platforms = n == 4 and 3 or n, specialization = 1, tramTrack = 0 }
			end
		end
		BP.truck_station = { file = dir .. "modular_terminal.con", params = terminal(true), depth = 45, half = 30 }
		BP.bus_station = { file = dir .. "modular_terminal.con", params = terminal(false), depth = 45, half = 30 }
		BP.road_depot = {
			file = function(y) return y < 1940 and "::/depots/road/road_depot_era_a/road_depot.con" or "::/depots/road/road_depot/road_depot.con" end,
			params = function() return {} end, depth = 31, half = 25, radius = 700, gap = 24,
		}
	end

	local function year() return C.time().year end

	local function construction(kind, pos, n, o)
		local bp = BP[kind] or error("unknown kind " .. tostring(kind), 0)
		local c = api.type.SimpleProposal.ConstructionEntity.new()
		local y = year()
		c.fileName = type(bp.file) == "function" and bp.file(y) or bp.file
		local p = bp.params(o or {}, y)
		p.seed = p.seed or 1
		p.year = y
		pure(p, "params")
		c.params = p
		c.transf = transf(pos, n)
		c.name = o and o.name or ""
		c.playerEntity = C.player()
		return c, bp
	end
	D.construction = construction

	-- ---------------- 找位置：沿附近街道的两侧取样，先按离目标的距离排序，再逐个校验
	function D.sites(kind, near, o)
		o = o or {}
		local bp = BP[kind] or error("unknown kind " .. tostring(kind), 0)
		local out = {}
		for _, e in ipairs(N.streetsNear(near, o.radius or bp.radius or 350)) do
			local L = N.length(e)
			if L >= 24 then
				local steps = math.max(1, math.floor(L / 22) - 1)
				for k = 1, steps do
					local t = k / (steps + 1)
					local p, d = N.at(e, t)
					local u = V.norm2(d)
					for _, side in ipairs({ 1, -1 }) do
						local n = { -u[2] * side, u[1] * side, 0 }
						local link = o.gap or bp.gap or 12
						local gap = bp.depth + link
						local at = { p[1] + n[1] * gap, p[2] + n[2] * gap, 0 }
						at[3] = N.height(at[1], at[2])
						-- 接驳路只有十几米，高差大就超坡度接不上；挖填也贵
						local dz = math.abs(at[3] - p[3])
						-- 要覆盖的点（工业的库存点、城市街区）必须都在车站辐射范围内，差几米货就不会来
						local reach = true
						for _, c in ipairs(o.cover or {}) do if C.dist(at, c) > (o.coverRadius or 155) then reach = false end end
						if dz < link * 0.13 and reach then out[#out + 1] = { edge = e, t = t, road = p, dir = u, n = n, pos = at, d = C.dist(at, near) + dz * 15 } end
					end
				end
			end
		end
		-- 调用方给了打分函数（客运站按覆盖人口）时，分数优先，距离只用来分高下
		if o.score then for _, x in ipairs(out) do x.score = o.score(x.pos) x.d = x.d - 2000 * x.score end end
		table.sort(out, function(a, b) return a.d < b.d end)
		return out
	end

	-- 建好的建筑里，没被冻结的街道端点就是留给玩家接路的口
	function D.openNodes(con)
		local c = C.comp(con, "CONSTRUCTION")
		local frozen = {}
		for _, n in ipairs(c.frozenNodes) do frozen[n] = true end
		local out = {}
		for _, eid in ipairs(c.frozenEdges) do
			local e = N.edge(eid)
			if e and e.street then
				for _, k in ipairs({ { e.n0, e.p0, V.mul(e.t0, -1) }, { e.n1, e.p1, e.t1 } }) do
					if not frozen[k[1]] then out[#out + 1] = { node = k[1], pos = k[2], dir = V.norm2(k[3]) } end
				end
			end
		end
		return out
	end

	-- 组件是指向游戏内存的引用，建过东西以后就可能失效，边也可能换编号：每次用之前按路面位置重新找一遍
	function D.refresh(site)
		local e = N.edge(site.edge.id)
		if e and C.dist((N.at(e, site.t)), site.road) < 3 then site.edge = e return site end
		local best
		for _, x in ipairs(N.streetsNear(site.road, 120)) do
			for i = 1, 19 do
				local d = C.dist((N.at(x, i / 20)), site.road)
				if not best or d < best.d then best = { e = x, t = i / 20, d = d } end
			end
		end
		if not best or best.d > 12 then error("the street at the site is gone", 0) end
		site.edge, site.t = best.e, best.t
		site.road = N.at(best.e, best.t)
		return site
	end

	-- 把建筑的接口连到街道边 e 的 t 处
	function D.connect(open, site)
		D.refresh(site)
		local P = N.proposal()
		local m, p, d = P.split(site.edge, site.t)
		local v = V.sub(p, open.pos)
		local l = V.len(v)
		P.edge(open.node, m, V.mul(open.dir, l), V.mul(V.mul(site.n, -1), l), { street = N.streetType() })
		return P
	end

	-- 建之前先验证这个路口能不能接：建了才发现接不上，拆掉要白亏四分之一
	function D.canLink(s, gap)
		D.refresh(s)
		local P = N.proposal()
		local m, p = P.split(s.edge, s.t)
		local q = { p[1] + s.n[1] * gap, p[2] + s.n[2] * gap }
		q[3] = N.height(q[1], q[2])
		P.edge(m, P.node(q), V.mul(s.n, gap), V.mul(s.n, gap), { street = N.streetType() })
		return N.check(P.finish())
	end

	-- 放一个建筑并接路。dry=true 只报价；失败会换下一个位置，最多试 tries 个
	function D.place(kind, near, o)
		o = o or {}
		local sites = D.sites(kind, near, o)
		if #sites == 0 then
			if o.cover and #D.sites(kind, near, { radius = o.radius, gap = o.gap }) > 0 then error("no roadside site close enough to cover the target's stocks; build a road closer first (build.road)", 0) end
			error("no usable street within " .. (o.radius or BP[kind].radius or 350) .. " m of the target", 0)
		end
		local why, linkFails, a_near = {}, 0, o.near
		local bp = BP[kind]
		local t0 = B.clock()
		for i = 1, math.min(#sites, o.tries or 80) do
			local s = sites[i]
			B.sleep(0)
			local P = N.proposal()
			P.con(construction(kind, s.pos, s.n, o))
			local chk = N.check(P.finish())
			if chk.ok and (chk.removesModules or 0) > 0 and not o.allowRemoval then
				chk.ok = false
				chk.messages[1] = "would demolish industry modules"
			end
			if chk.ok then
				local lk = D.canLink(s, o.gap or bp.gap or 12)
				if not lk.ok then chk = { ok = false, messages = { "junction: " .. (lk.messages[1] or "critical") } } end
			end
			if chk.ok then
				if o.dry then return { cost = chk.cost, pos = C.xyz(s.pos), road = C.xyz(s.road), distance = math.floor(C.dist(s.pos, near)), tried = i } end
				local r = N.commit(P)
				local con = r.entities[1]
				for _, e in ipairs(r.entities) do if C.comp(e, "CONSTRUCTION") then con = e end end
				local open = D.openNodes(con)[1]
				local linked, err
				if open then
					local ok, e2 = pcall(function() return N.commit(D.connect(open, s)) end)
					if ok then linked = e2 else err = tostring(e2) end
				else
					err = "no open street node"
				end
				if not linked then
					-- 接不上路的车站没有用：拆掉（60 秒内游戏按 75% 退款），换下一个位置
					local pr = N.proposal()
					pr.removeCon(con)
					pcall(N.commit, pr)
					why[#why + 1] = "link: " .. err
					B.ev("build_retry", { what = kind, pos = C.xyz(s.pos), why = err })
					linkFails = linkFails + 1
					if linkFails >= 2 then error("built twice but could not connect to the road, stopped to save money: " .. err, 0) end
				else
					local cc = C.comp(con, "CONSTRUCTION")
					local out = { construction = con, cost = r.cost + linked.cost, paid = (r.paid or 0) + (linked.paid or 0), pos = C.xyz(s.pos), distance = math.floor(C.dist(s.pos, near)), tried = i }
					if cc.stations[1] then
						out.station = cc.stations[1]
						out.stationGroup = api.engine.system.stationGroupSystem.getStationGroup(cc.stations[1])
						out.terminals = #C.comp(cc.stations[1], "STATION").terminals
						if D.covers and a_near then out.covers = D.covers(cc.stations[1], a_near) end
					end
					if cc.depots[1] then out.depot = cc.depots[1] end
					return out
				end
			else
				why[#why + 1] = chk.messages[1] or "critical"
			end
			-- 校验不便宜，隔几个让一帧，别卡住界面
			if i % 4 == 0 then B.sleep(1) end
			if B.clock() - t0 > (o.seconds or 25) then break end
		end
		local cnt = {}
		for _, w in ipairs(why) do cnt[w] = (cnt[w] or 0) + 1 end
		local s = {}
		for w, n in pairs(cnt) do s[#s + 1] = n .. "x " .. w end
		error("no buildable site for " .. kind .. " (" .. #why .. " tried): " .. table.concat(s, "; "), 0)
	end

	-- 目标可以是实体 id（工业、城市、车站）或坐标 [x,y]
	function D.target(a)
		if a.pos then return a.pos end
		local id = a.near or error("need near=<entity id> or pos=[x,y]", 0)
		if a.cover and a.cover[1] then
			local x, y = 0, 0
			for _, c in ipairs(a.cover) do x, y = x + c[1], y + c[2] end
			return { x / #a.cover, y / #a.cover, 0 }
		end
		local c = C.comp(id, "CONSTRUCTION")
		if c then local col = c.transf:cols(3) return { col.x, col.y, col.z } end
		if tf2 then
			local e = B.onMain(function() return game.interface.getEntity(id) end)
			if e and e.position then return e.position end
		end
		local p = D.positionTF3 and D.positionTF3(id)
		if p then return p end
		error("cannot locate entity " .. tostring(id), 0)
	end

	local AS = { async = true }
	B.reg("build.station", "在目标附近建车站并接到路上。kind=truck_station/bus_station，near=实体id 或 pos=[x,y]，cargo=要装卸的货种（用来保证覆盖到对应库存点）；dry=true 只报价。装货必须用车站，路边停靠点只能卸货", function(a)
		C.free()
		local kind = a.kind or "truck_station"
		if D.coverTF3 and a.near and not a.cover then a.cover = D.coverTF3(a.near, a.cargo) end
		if D.paxScore and kind == "bus_station" and a.near and C.comp(a.near, "TOWN") then a.score, a.radius = D.paxScore(a.near), a.radius or 600 end
		return D.place(kind, D.target(a), a)
	end, AS)
	B.reg("build.depot", "在目标附近建公路车库并接到路上", function(a) C.free() return D.place(a.kind or "road_depot", D.target(a), a) end, AS)
	B.reg("build.sites", "列出候选位置（不校验）", function(a)
		C.need()
		local o = B.arr()
		for i, s in ipairs(D.sites(a.kind or "truck_station", D.target(a), a)) do if i <= (a.n or 10) then o[i] = { pos = C.xyz(s.pos), road = C.xyz(s.road), edge = s.edge.id, score = math.floor(s.d) } end end
		return o
	end, { async = true, read = true })
	B.reg("bulldoze", "拆除自己的建筑", function(a)
		C.free()
		local id = a.id or error("id required", 0)
		if not C.mine(id) then error("entity " .. id .. " is not yours", 0) end
		local P = N.proposal()
		P.removeCon(id)
		return N.commit(P)
	end, AS)
end
