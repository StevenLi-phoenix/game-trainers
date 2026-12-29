-- 路网几何：附近的路、边上的点、把一条边切开、两点之间接一段路。
return function(B)
	local C = B.C
	local N = {}
	B.N = N
	local V = {}
	N.V = V
	function V.add(a, b) return { a[1] + b[1], a[2] + b[2], a[3] + b[3] } end
	function V.sub(a, b) return { a[1] - b[1], a[2] - b[2], a[3] - b[3] } end
	function V.mul(a, k) return { a[1] * k, a[2] * k, a[3] * k } end
	function V.len(a) return math.sqrt(a[1] ^ 2 + a[2] ^ 2 + a[3] ^ 2) end
	function V.len2(a) return math.sqrt(a[1] ^ 2 + a[2] ^ 2) end
	function V.norm2(a) local l = V.len2(a) return { a[1] / l, a[2] / l, 0 } end
	function V.of(v) return { v.x or v[1], v.y or v[2], v.z or v[3] or 0 } end
	function V.ud(v) return api.type.Vec3f.new(v[1], v[2], v[3]) end

	function N.height(x, y) return api.engine.terrain.getHeightAt(api.type.Vec2f.new(x, y)) end

	-- 边是三次 Hermite 曲线：两端点 + 两端切线
	function N.edge(id)
		local c = C.comp(id, "BASE_EDGE")
		if not c then return nil end
		local n0, n1 = C.comp(c.node0, "BASE_NODE"), C.comp(c.node1, "BASE_NODE")
		local s = C.comp(id, "BASE_EDGE_STREET")
		return { id = id, n0 = c.node0, n1 = c.node1, p0 = V.of(n0.position), p1 = V.of(n1.position), t0 = V.of(c.tangent0), t1 = V.of(c.tangent1), street = s ~= nil, comp = c, scomp = s }
	end
	function N.at(e, t)
		local t2, t3 = t * t, t * t * t
		local a, b, c, d = 2 * t3 - 3 * t2 + 1, t3 - 2 * t2 + t, -2 * t3 + 3 * t2, t3 - t2
		local p, q = {}, {}
		for i = 1, 3 do
			p[i] = a * e.p0[i] + b * e.t0[i] + c * e.p1[i] + d * e.t1[i]
			q[i] = (6 * t2 - 6 * t) * e.p0[i] + (3 * t2 - 4 * t + 1) * e.t0[i] + (6 * t - 6 * t2) * e.p1[i] + (3 * t2 - 2 * t) * e.t1[i]
		end
		return p, q
	end
	function N.length(e)
		local l, last = 0, e.p0
		for i = 1, 8 do local p = N.at(e, i / 8) l = l + V.len(V.sub(p, last)) last = p end
		return l
	end

	-- 半径内的街道边。owned=true 时也返回属于建筑的边
	function N.streetsNear(pos, radius, owned)
		local out = {}
		local function take(id)
			local e = N.edge(id)
			if e and e.street then
				local con = api.engine.system.streetConnectorSystem.getConstructionEntityForEdge(id)
				if owned or not con or con < 0 then out[#out + 1] = e end
			end
		end
		if B.game == "tf2" then
			local ids = B.onMain(function() return game.interface.getEntities({ pos = { pos[1], pos[2] }, radius = radius }, { type = "BASE_EDGE" }) end)
			for _, id in ipairs(ids) do take(id) end
		else
			for _, id in pairs(api.engine.util.octree.findEntitiesInCircle(api.type.Vec2f.new(pos[1], pos[2]), radius, C.T().BASE_EDGE)) do take(id) end
		end
		return out
	end

	-- 街道类型：按名字找，名字里带年代的取当前能用的。TF2 返回类型编号，TF3 返回模板 {name, tmpl}
	function N.streetType(name)
		if B.game == "tf3" then
			name = name or (C.time().year >= 1940 and "::/infrastructure/street/country/country_new_small.street_template" or "::/infrastructure/street/country/country_old_small.street_template")
			local id = api.res.streetTemplateRep.find(name)
			if not id or id < 0 then error("unknown street template " .. name, 0) end
			return { name = name, tmpl = api.res.streetTemplateRep.get(id) }
		end
		local rep = api.res.streetTypeRep
		if name then
			local id = rep.find(name)
			if not id or id < 0 then error("unknown street type " .. name, 0) end
			return id
		end
		local y = C.time().year or 1900
		return rep.find(y >= 1925 and "standard/country_small_new.lua" or "standard/country_small_old.lua")
	end

	-- 提案构造器：新实体用递减负数编号
	function N.proposal()
		local tf3 = B.game == "tf3"
		local P = { raw = api.type.SimpleProposal.new(), n = 0, nodes = {}, edges = {}, rmE = {}, rmN = {}, cons = {}, rmC = {}, at = {}, heir = {} }
		function P.id() P.n = P.n - 1 return P.n end
		function P.node(pos)
			local n = api.type.NodeAndEntity.new()
			n.entity = P.id()
			n.comp.position = V.ud(pos)
			P.nodes[#P.nodes + 1] = n
			P.at[n.entity] = pos
			return n.entity
		end
		local function posOf(id) return P.at[id] or V.of(C.comp(id, "BASE_NODE").position) end
		-- o.like：照着哪条已有的边复制类型；否则用 o.street（N.streetType 的返回值）
		function P.edge(a, b, ta, tb, o)
			local s = api.type.SegmentAndEntity.new()
			s.entity = P.id()
			s.comp.node0, s.comp.node1 = a, b
			s.comp.tangent0, s.comp.tangent1 = V.ud(ta), V.ud(tb)
			local e = o.like
			if tf3 then
				s.comp.position0, s.comp.position1 = V.ud(posOf(a)), V.ud(posOf(b))
				if e then
					local c = e.comp
					s.type = e.street and 0 or 1
					s.comp.type, s.comp.typeIndex = c.type, c.typeIndex
					s.comp.laneConfigs, s.comp.roadTemplate, s.comp.roadStyle, s.comp.roadType = c.laneConfigs, c.roadTemplate, c.roadStyle, c.roadType
					s.comp.roadDevelopmentLocked = c.roadDevelopmentLocked
				else
					s.type = 0
					s.comp.type = api.type["enum"].BaseEdgeType.NORMAL
					s.comp.typeIndex = -1
					s.comp.laneConfigs, s.comp.roadTemplate, s.comp.roadStyle = o.street.tmpl.laneConfigs, o.street.name, o.street.tmpl.streetStyle
					s.comp.roadType = api.type["enum"].RoadType.STREET
				end
			elseif e then
				s.type = e.street and 0 or 1
				s.comp.type, s.comp.typeIndex = e.comp.type, e.comp.typeIndex
				if e.street then s.streetEdge = e.scomp else s.trackEdge = C.comp(e.id, "BASE_EDGE_TRACK") end
			else
				s.comp.type = o.kind or 0 -- 0 地面 1 桥 2 隧道
				s.comp.typeIndex = o.typeIndex or -1
				if o.track then
					s.type = 1
					s.trackEdge.trackType = o.track
					s.trackEdge.catenary = o.catenary or false
				else
					s.type = 0
					s.streetEdge.streetType = o.street
				end
			end
			-- 归属：复制的边保持原主，新修的归玩家
			local own = e and C.comp(e.id, "PLAYER_OWNED")
			if own then
				s.playerOwned = own
			elseif not e then
				local po = api.type.PlayerOwned.new()
				po.player = C.player()
				s.playerOwned = po
			end
			P.edges[#P.edges + 1] = s
			return s.entity
		end
		function P.removeEdge(id) P.rmE[#P.rmE + 1] = id end
		-- 在 t 处切开一条边，返回新节点编号
		function P.split(e, t)
			local p, d = N.at(e, t)
			local m = P.node(p)
			local a = P.edge(e.n0, m, V.mul(e.t0, t), V.mul(d, t), { like = e })
			local b = P.edge(m, e.n1, V.mul(d, 1 - t), V.mul(e.t1, 1 - t), { like = e })
			P.removeEdge(e.id)
			-- 旧边在它两端路口处分别由哪条新边接替
			P.heir[e.n0 .. ":" .. e.id], P.heir[e.n1 .. ":" .. e.id] = a, b
			return m, p, d
		end
		function P.con(c) P.cons[#P.cons + 1] = c end
		function P.removeCon(id) P.rmC[#P.rmC + 1] = id end
		function P.finish()
			local sp = P.raw.streetProposal
			if tf3 then
				sp.nodeConfigsToAdd, sp.nodeConfigsToRemove = N.laneConfigs(P)
				-- TF3 的数组字段要整体赋值
				sp.nodesToAdd, sp.edgesToAdd, sp.edgesToRemove, sp.nodesToRemove = P.nodes, P.edges, P.rmE, P.rmN
				P.raw.constructionsToAdd, P.raw.constructionsToRemove = P.cons, P.rmC
				return P.raw
			end
			for i, n in ipairs(P.nodes) do sp.nodesToAdd[i] = n end
			for i, s in ipairs(P.edges) do sp.edgesToAdd[i] = s end
			for i, id in ipairs(P.rmE) do sp.edgesToRemove[i] = id end
			for i, id in ipairs(P.rmN) do sp.nodesToRemove[i] = id end
			for i, c in ipairs(P.cons) do P.raw.constructionsToAdd[i] = c end
			if #P.rmC > 0 then P.raw.constructionsToRemove = P.rmC end
			return P.raw
		end
		return P
	end

	-- TF3 的每个路口都有一份“哪条车道通向哪条车道”的配置，引用着边的编号。
	-- 提案里拆了边却不更新它会断言失败；只删不补，路口就没有连接，车过不去。
	-- 所以凡是提案碰到的路口都重算：原有连接保留（旧边换成接替它的新边），涉及新路段的按默认规则补上。
	function N.laneConfigs(P)
		local TRUCK = api.type["enum"].TransportMode.TRUCK
		local sys = api.engine.system.streetSystem
		local gone, touched, addedAt, isNew = {}, {}, {}, {}
		for _, id in ipairs(P.rmE) do
			gone[id] = true
			local c = C.comp(id, "BASE_EDGE")
			touched[c.node0], touched[c.node1] = true, true
		end
		local heirs = {}
		for _, h in pairs(P.heir) do heirs[h] = true end
		for _, s in ipairs(P.edges) do
			for _, k in ipairs({ { s.comp.node0, true }, { s.comp.node1, false } }) do
				local n = k[1]
				touched[n] = true
				addedAt[n] = addedAt[n] or {}
				table.insert(addedAt[n], { id = s.entity, lanes = s.comp.laneConfigs, starts = k[2] })
			end
			isNew[s.entity] = true
		end
		-- 车道编号：站在路口朝这条路看，从左到右 0 起
		local function split(seg)
			local inn, out, n = {}, {}, #seg.lanes
			for i = 1, n do
				local l = seg.lanes[i]
				if l.transportModes[TRUCK] then
					local idx = seg.starts and i - 1 or n - i
					if l.forward == seg.starts then out[#out + 1] = idx else inn[#inn + 1] = idx end
				end
			end
			table.sort(inn) table.sort(out)
			return inn, out
		end
		local add, rm = {}, {}
		for n in pairs(touched) do
			local old = n >= 0 and C.comp(n, "BASE_NODE_CONFIG") or nil
			local segs, known = {}, {}
			if n >= 0 then
				for _, g in ipairs(sys.getNodeStreetSegments(n)) do
					if not gone[g] then
						local c = C.comp(g, "BASE_EDGE")
						segs[#segs + 1] = { id = g, lanes = c.laneConfigs, starts = c.node0 == n }
					end
				end
			end
			for _, x in ipairs(addedAt[n] or {}) do segs[#segs + 1] = x end
			local cfg = api.type.BaseNodeConfig.new()
			local lc = {}
			local function put(a, la, b, lb, road, tram)
				local x = api.type.LaneConnection.new()
				x.segment0, x.lane0, x.segment1, x.lane1, x.withRoad, x.withTram = a, la, b, lb, road, tram
				lc[#lc + 1] = x
			end
			local function now(g) return gone[g] and P.heir[n .. ":" .. g] or not gone[g] and g or nil end
			if old then
				for _, x in ipairs(old.laneConnections) do
					local a, b = now(x.segment0), now(x.segment1)
					if a and b then put(a, x.lane0, b, x.lane1, x.withRoad, x.withTram) known[a .. ">" .. b] = true end
				end
				local cw = {}
				for _, g in ipairs(old.crosswalks) do local h = now(g) if h then cw[#cw + 1] = h end end
				cfg.crosswalks = cw
				cfg.trafficLightPreference, cfg.trafficLightConfig, cfg.doubleSlipSwitch = old.trafficLightPreference, old.trafficLightConfig, old.doubleSlipSwitch
				rm[#rm + 1] = n
			end
			-- 旧路口上原本就没有的连接（比如禁止转向）保持没有；只给真正新增的路段补
			local function fresh(g) return isNew[g] and not heirs[g] end
			for _, a in ipairs(segs) do
				local inn = split(a)
				for _, b in ipairs(segs) do
					if a.id ~= b.id and not known[a.id .. ">" .. b.id] and (n < 0 or not old or #old.laneConnections == 0 or fresh(a.id) or fresh(b.id)) then
						local _, out = split(b)
						if #inn > 0 and #out > 0 then
							for i = 1, math.max(#inn, #out) do put(a.id, inn[math.min(i, #inn)], b.id, out[math.min(i, #out)], true, false) end
						end
					end
				end
			end
			cfg.laneConnections = lc
			local x = api.type.BaseNodeLaneConnectionAndEntity.new()
			x.entity, x.comp = n, cfg
			add[#add + 1] = x
		end
		return add, rm
	end

	function N.context()
		local ctx = api.type.Context.new()
		ctx.player = C.player()
		return ctx
	end

	-- 校验：费用、错误信息。和玩家拖着蓝图时看到的一样
	function N.check(raw)
		local d = api.engine.util.proposal.makeProposalData(raw, N.context())
		local r = { cost = d.costs, critical = d.errorState.critical, messages = B.arr(), warnings = B.arr() }
		for _, m in ipairs(d.errorState.messages) do r.messages[#r.messages + 1] = tostring(m) end
		for _, m in ipairs(d.errorState.warnings or {}) do r.warnings[#r.warnings + 1] = tostring(m) end
		r.ok = not r.critical and #r.messages == 0
		if d.collisionInfo and d.collisionInfo.collisionEntities then
			r.collisions = #d.collisionInfo.collisionEntities
		end
		-- TF3 允许把车站盖在工业的可拆模块（矿坑、田地）上：会自动拆掉模块，每块收 20 万，而报价里不含这笔
		if B.game == "tf3" then r.removesModules = #d.collisionInfo.removableModules end
		return r
	end
	-- 提交；必须在 async 命令里。钱不够、有错误都拒绝。返回 {cost, entities, paid}
	function N.commit(P, o)
		o = o or {}
		local raw = P.finish and P.finish() or P
		local chk = N.check(raw)
		if o.dry then return chk end
		if not chk.ok then error("cannot build: " .. (chk.messages[1] or "critical error") .. (chk.collisions and (" (collisions " .. chk.collisions .. ")") or ""), 0) end
		local before = C.balance()
		if before and chk.cost > before then error(string.format("not enough money: need %.0f, have %.0f", chk.cost, before), 0) end
		local ok, res, made = C.send(C.make.buildProposal(raw, N.context(), false))
		if not ok then error("the game rejected the proposal: " .. (chk.messages[1] or "no message"), 0) end
		local ents = B.arr()
		if B.game == "tf3" then for _, e in ipairs(made or {}) do ents[#ents + 1] = e[1] end
		else for _, e in ipairs(res.resultEntities or {}) do ents[#ents + 1] = e end end
		B.sleep(2)
		local after = C.balance()
		local paid = before and after and before - after
		if paid and paid > chk.cost * 1.2 + 5000 then B.ev("overcharge", { quoted = chk.cost, paid = paid }) end
		return { cost = chk.cost, paid = paid, entities = ents, raw = res }
	end
end
