-- 公路网距离查询，和按地形选线修连接路。
return function(B)
	local C, N = B.C, B.N
	local V = N.V
	local tf2 = B.game == "tf2"
	local R = {}
	B.R = R

	-- 离 pos 最近的街道边和边上参数
	function R.nearest(pos, radius)
		local best
		for _, r in ipairs({ radius or 150, 400, 900 }) do
			for _, e in ipairs(N.streetsNear(pos, r)) do
				local L = N.length(e)
				local k = math.max(2, math.floor(L / 12))
				for i = 0, k do
					local t = i / k
					local p, d = N.at(e, t)
					local dd = C.dist(p, pos)
					if not best or dd < best.d then best = { edge = e, t = t, p = p, dir = d, d = dd, len = L } end
				end
			end
			if best then return best end
		end
	end

	local function mode()
		return api.type["enum"].TransportMode.TRUCK
	end

	-- 两个街道边之间的行车距离；到不了返回 nil
	function R.distance(a, b)
		if a.edge.id == b.edge.id then return math.abs(a.t - b.t) * a.len end
		local starts, dests = {}, {}
		local ta = C.comp(a.edge.id, "TRANSPORT_NETWORK")
		for i = 0, #ta.edges - 1 do
			for _, dir in ipairs({ true, false }) do
				starts[#starts + 1] = R.edl(api.type.EdgeId.new(a.edge.id, i), dir)
			end
		end
		local tb = C.comp(b.edge.id, "TRANSPORT_NETWORK")
		local nn = {}
		for i = 0, #tb.edges - 1 do
			local e = tb.edges[i + 1]
			for _, c in ipairs(e.conns or {}) do nn[c.entity .. "/" .. c.index] = { c.entity, c.index } end
		end
		for _, c in pairs(nn) do dests[#dests + 1] = api.type.NodeId.new(c[1], c[2]) end
		local path = api.engine.util.pathfinding.findPath(starts, dests, { mode() }, 200000)
		local n, total, last = #path, 0, nil
		if n == 0 then return nil end
		for i = 1, n do
			local x = path[i]
			local id = x.entity and x or x[1]
			if id.entity ~= last then
				last = id.entity
				local e = N.edge(id.entity)
				if e then total = total + N.length(e) end
			end
		end
		return total
	end
	function R.edl(eid, dir) return api.type.EdgeIdDirAndLength.new(eid, dir, 0) end

	-- ---------------- 选线
	function R.water()
		local w = C.comp(C.world(), "TERRAIN")
		return w and w.waterLevel or -1e9
	end
	-- 禁区：别的建筑周围。端点附近放开，否则出不了门
	local function obstacles(a, b, margin)
		local mid = { (a[1] + b[1]) / 2, (a[2] + b[2]) / 2 }
		local rad = C.dist(a, b) / 2 + 1500
		local out = {}
		if tf2 then
			local list = B.onMain(function() return game.interface.getEntities({ pos = mid, radius = rad }, { type = "CONSTRUCTION", includeData = true }) end)
			for _, e in pairs(list) do
				if e.position then
					local ind = e.simBuildings and e.simBuildings[1]
					out[#out + 1] = { e.position[1], e.position[2], ind and margin or 35 }
				end
			end
		else
			for _, e in ipairs(R.obstaclesTF3(mid, rad, margin)) do out[#out + 1] = e end
		end
		return out
	end

	-- 网格 A*：每步代价 = 距离 ×(1 + 坡度惩罚)；水面和建筑禁行；沿现有道路走便宜
	function R.search(a, b, extra, cell)
		cell = cell or 50
		local water = R.water()
		local obs = obstacles(a, b, 130)
		for _, x in ipairs(extra or {}) do obs[#obs + 1] = x end
		local grid = {}
		for _, o in ipairs(obs) do
			local r = math.ceil(o[3] / cell)
			local cx, cy = math.floor(o[1] / cell + 0.5), math.floor(o[2] / cell + 0.5)
			for i = -r, r do for j = -r, r do
				local x, y = (cx + i) * cell, (cy + j) * cell
				if (x - o[1]) ^ 2 + (y - o[2]) ^ 2 <= o[3] ^ 2 then grid[(cx + i) * 100000 + cy + j] = true end
			end end
		end
		local hc = {}
		local function h(i, j)
			local k = i * 100000 + j
			local v = hc[k]
			if v == nil then
				local x, y = i * cell, j * cell
				v = api.engine.terrain.isValidCoordinate(api.type.Vec2f.new(x, y)) and N.height(x, y) or false
				hc[k] = v
			end
			return v
		end
		local si, sj, gi, gj = math.floor(a[1] / cell + 0.5), math.floor(a[2] / cell + 0.5), math.floor(b[1] / cell + 0.5), math.floor(b[2] / cell + 0.5)
		local function free(i, j)
			if (i - si) ^ 2 + (j - sj) ^ 2 <= 4 or (i - gi) ^ 2 + (j - gj) ^ 2 <= 4 then return true end
			return not grid[i * 100000 + j]
		end
		local open, g, from, closed = {}, {}, {}, {}
		-- 二叉堆
		local function push(f, k) local n = #open + 1 open[n] = { f, k } while n > 1 do local p = math.floor(n / 2) if open[p][1] <= open[n][1] then break end open[p], open[n] = open[n], open[p] n = p end end
		local function pop()
			local top, n = open[1], #open
			open[1] = open[n] open[n] = nil n = n - 1
			local i = 1
			while true do
				local l, s = i * 2, i
				if l <= n and open[l][1] < open[s][1] then s = l end
				if l + 1 <= n and open[l + 1][1] < open[s][1] then s = l + 1 end
				if s == i then break end
				open[i], open[s] = open[s], open[i] i = s
			end
			return top
		end
		local dirs = { { 1, 0 }, { -1, 0 }, { 0, 1 }, { 0, -1 }, { 1, 1 }, { 1, -1 }, { -1, 1 }, { -1, -1 }, { 2, 1 }, { 2, -1 }, { -2, 1 }, { -2, -1 }, { 1, 2 }, { 1, -2 }, { -1, 2 }, { -1, -2 } }
		local function key(i, j) return (i + 5000) * 100000 + (j + 5000) end
		local start, goal = key(si, sj), key(gi, gj)
		g[start] = 0
		push(0, start)
		local expanded = 0
		while #open > 0 do
			local cur = pop()[2]
			if cur == goal then break end
			if not closed[cur] then
				closed[cur] = true
				expanded = expanded + 1
				if expanded > 60000 then return nil, "search too large" end
				if expanded % 1500 == 0 then B.sleep(1) end
				local i, j = math.floor(cur / 100000) - 5000, cur % 100000 - 5000
				local z = h(i, j)
				for _, d in ipairs(dirs) do
					local ni, nj = i + d[1], j + d[2]
					local k = key(ni, nj)
					if not closed[k] then
						local nz = h(ni, nj)
						if nz and nz > water + 1.5 and free(ni, nj) then
							local L = math.sqrt(d[1] ^ 2 + d[2] ^ 2) * cell
							local s = math.abs(nz - z) / L
							if s < 0.22 then
								local c = g[cur] + L * (1 + 60 * s * s)
								if not g[k] or c < g[k] then
									g[k] = c
									from[k] = cur
									push(c + math.sqrt((ni - gi) ^ 2 + (nj - gj) ^ 2) * cell, k)
								end
							end
						end
					end
				end
			end
		end
		if not from[goal] then return nil, "no land route (water, slopes or buildings in the way)" end
		local pts, k = {}, goal
		while k do
			table.insert(pts, 1, { (math.floor(k / 100000) - 5000) * cell, (k % 100000 - 5000) * cell })
			k = from[k]
		end
		return pts
	end

	-- 平滑再等距取点：网格路线全是折角，直接用会“曲线半径过小”
	local function smooth(pts, iters, spacing)
		-- 先加密到 20 m，两端各固定一小段保证按引出方向出发
		local d = { pts[1] }
		for i = 2, #pts do
			local p, q = pts[i - 1], pts[i]
			local n = math.max(1, math.floor(C.dist(p, q) / 20))
			for k = 1, n do d[#d + 1] = { p[1] + (q[1] - p[1]) * k / n, p[2] + (q[2] - p[2]) * k / n } end
		end
		for _ = 1, iters do
			local o = { d[1], d[2] }
			for i = 3, #d - 2 do o[i] = { (d[i - 1][1] + 2 * d[i][1] + d[i + 1][1]) / 4, (d[i - 1][2] + 2 * d[i][2] + d[i + 1][2]) / 4 } end
			if #d >= 4 then o[#d - 1] = d[#d - 1] o[#d] = d[#d] end
			if #d >= 4 then d = o end
		end
		local len = 0
		for i = 2, #d do len = len + C.dist(d[i - 1], d[i]) end
		local n = math.max(1, math.floor(len / spacing + 0.5))
		local step, out, acc, want = len / n, { d[1] }, 0, len / n
		for i = 2, #d do
			local l = C.dist(d[i - 1], d[i])
			while acc + l >= want - 1e-6 and #out < n do
				local t = (want - acc) / l
				out[#out + 1] = { d[i - 1][1] + (d[i][1] - d[i - 1][1]) * t, d[i - 1][2] + (d[i][2] - d[i - 1][2]) * t }
				want = want + step
			end
			acc = acc + l
		end
		out[#out + 1] = d[#d]
		return out
	end

	local STUB = 45
	-- 接入点候选：目标附近的街道上取点，向两侧各引一小段，用提案校验挑出真能接的
	function R.ends(pos, toward, o)
		o = o or {}
		local list = {}
		for _, e in ipairs(N.streetsNear(pos, o.radius or 400)) do
			local L = N.length(e)
			if L >= 30 then
				local k = math.max(1, math.floor(L / 45))
				for i = 1, k do
					local t = i / (k + 1)
					local p, d = N.at(e, t)
					local u = V.norm2(d)
					for _, side in ipairs({ 1, -1 }) do
						local n = { -u[2] * side, u[1] * side, 0 }
						local w = { toward[1] - p[1], toward[2] - p[2] }
						local wl = math.sqrt(w[1] ^ 2 + w[2] ^ 2)
						local face = (w[1] * n[1] + w[2] * n[2]) / wl
						-- 离目标近、朝着对面的优先
						list[#list + 1] = { edge = e, t = t, p = p, dir = d, n = n, len = L, score = C.dist(p, pos) + wl * 0.6 - face * 150 }
					end
				end
			end
		end
		table.sort(list, function(x, y) return x.score < y.score end)
		local out = {}
		for i = 1, math.min(#list, 60) do
			local c = list[i]
			local P = N.proposal()
			local m = P.split(c.edge, c.t)
			local q = { c.p[1] + c.n[1] * STUB, c.p[2] + c.n[2] * STUB }
			q[3] = N.height(q[1], q[2])
			P.edge(m, P.node(q), V.mul(c.n, STUB), V.mul(c.n, STUB), { street = N.streetType() })
			if N.check(P.finish()).ok then c.q = q out[#out + 1] = c end
			if #out >= (o.want or 4) then break end
			if i % 6 == 0 then B.sleep(1) end
		end
		return out
	end

	-- 路线和现有街道的交点：[{i=第几段, edge, t, p}]
	local function crossings(all, skip)
		local seen, edges = {}, {}
		for i = 1, #all - 1 do
			local m = { (all[i][1] + all[i + 1][1]) / 2, (all[i][2] + all[i + 1][2]) / 2 }
			for _, e in ipairs(N.streetsNear(m, 140)) do if not seen[e.id] and not skip[e.id] then seen[e.id] = true edges[#edges + 1] = e end end
		end
		local out = {}
		for _, e in ipairs(edges) do
			local K = math.max(2, math.ceil(N.length(e) / 25))
			local last = e.p0
			for k = 1, K do
				local cur = N.at(e, k / K)
				for i = 1, #all - 1 do
					local a, b = all[i], all[i + 1]
					local rx, ry, sx, sy = b[1] - a[1], b[2] - a[2], cur[1] - last[1], cur[2] - last[2]
					local den = rx * sy - ry * sx
					if math.abs(den) > 1e-9 then
						local u = ((last[1] - a[1]) * sy - (last[2] - a[2]) * sx) / den
						local v = ((last[1] - a[1]) * ry - (last[2] - a[2]) * rx) / den
						if u >= 0 and u <= 1 and v >= 0 and v <= 1 then
							local t = (k - 1 + v) / K
							out[#out + 1] = { at = i + u, edge = e, t = t, p = (N.at(e, t)) }
						end
					end
				end
				last = cur
			end
		end
		table.sort(out, function(x, y) return x.at < y.at end)
		return out
	end

	-- 选线并组装提案。a、b 是 R.ends 给出的接入点
	function R.proposal(a, b, o)
		o = o or {}
		local raw, why = R.search(a.q, b.q, o.avoid, o.cell)
		if not raw then return nil, why end
		-- 贴着引出点的网格点会逼出急弯，去掉
		local clean = { a.q }
		for i = 2, #raw - 1 do if C.dist(raw[i], a.q) > 70 and C.dist(raw[i], b.q) > 70 then clean[#clean + 1] = raw[i] end end
		clean[#clean + 1] = b.q
		local all = { a.p }
		for _, p in ipairs(smooth(clean, 25, o.spacing or 85)) do all[#all + 1] = { p[1], p[2], N.height(p[1], p[2]) } end
		all[#all + 1] = b.p
		local P = N.proposal()
		local street = N.streetType(o.street)
		-- 相交处做成路口：把交点插进路线，删掉挨得太近的原有点
		local cr = crossings(all, { [a.edge.id] = true, [b.edge.id] = true })
		local joints, used = {}, {}
		if #cr > 0 then
			local m, ci = {}, 1
			for i = 1, #all do
				m[#m + 1] = { p = all[i], fixed = i <= 2 or i >= #all - 1 }
				while cr[ci] and cr[ci].at < i + 1 do
					if used[cr[ci].edge.id] then return nil, "crosses the same street twice" end
					used[cr[ci].edge.id] = true
					m[#m + 1] = { p = cr[ci].p, cross = cr[ci], fixed = true }
					ci = ci + 1
				end
			end
			all = {}
			for i, x in ipairs(m) do
				local near = false
				if not x.fixed then for _, y in ipairs(m) do if y.cross and C.dist(x.p, y.p) < 45 then near = true end end end
				if not near then all[#all + 1] = x.p if x.cross then joints[#all] = x.cross end end
			end
		end
		local tan = { a.n }
		for i = 2, #all - 1 do local t = V.sub(all[i + 1], all[i - 1]) tan[i] = V.mul(t, 1 / V.len(t)) end
		tan[#all] = V.mul(b.n, -1)
		local function join(e, t)
			local L = N.length(e)
			if t * L < 14 then return e.n0, e.p0 end
			if (1 - t) * L < 14 then return e.n1, e.p1 end
			return P.split(e, t)
		end
		local ids = { (P.split(a.edge, a.t)) }
		for i = 2, #all - 1 do
			if joints[i] then ids[i], all[i] = join(joints[i].edge, joints[i].t) else ids[i] = P.node(all[i]) end
		end
		ids[#all] = P.split(b.edge, b.t)
		local L = 0
		for i = 1, #all - 1 do
			local l = V.len(V.sub(all[i + 1], all[i]))
			L = L + l
			P.edge(ids[i], ids[i + 1], V.mul(tan[i], l), V.mul(tan[i + 1], l), { street = street })
		end
		return P, L, all
	end

	-- 修路。逐组接入点尝试；撞到东西就把它标成禁区重新选线
	function R.build(posA, posB, o)
		o = o or {}
		local as, bs = R.ends(posA, posB, o), R.ends(posB, posA, o)
		if #as == 0 or #bs == 0 then error("no usable junction near " .. (#as == 0 and "a" or "b"), 0) end
		local why, avoid, tries, best = {}, {}, 0, nil
		for ia = 1, #as do
			for ib = 1, #bs do
				if tries >= (o.tries or 14) then break end
				if as[ia].edge.id ~= bs[ib].edge.id then
					for _ = 1, 3 do
						tries = tries + 1
						local P, L = R.proposal(as[ia], bs[ib], { street = o.street, avoid = avoid, cell = o.cell })
						if not P then why[#why + 1] = L break end
						local raw = P.finish()
						local d = api.engine.util.proposal.makeProposalData(raw, N.context())
						if not d.errorState.critical and #d.errorState.messages == 0 then
							if not best or d.costs < best.cost then best = { raw = raw, cost = d.costs, length = math.floor(L), a = C.xyz(as[ia].p), b = C.xyz(bs[ib].p) } end
							break
						end
						why[#why + 1] = d.errorState.messages[1] or "critical error"
						local added = 0
						for _, x in ipairs(d.collisionInfo.collisionEntities) do
							local p = R.where(x.entity)
							if p and C.dist(p, as[ia].q) > 80 and C.dist(p, bs[ib].q) > 80 then avoid[#avoid + 1] = { p[1], p[2], 90 } added = added + 1 end
						end
						B.sleep(1)
						if added == 0 then break end
					end
				end
				if best and tries >= 3 then break end
			end
			if best then break end
		end
		if not best then
			local cnt, s = {}, {}
			for _, w in ipairs(why) do cnt[w] = (cnt[w] or 0) + 1 end
			for w, n in pairs(cnt) do s[#s + 1] = n .. "x " .. w end
			error("no buildable road (" .. tries .. " tries): " .. table.concat(s, "; "), 0)
		end
		local r = { cost = best.cost, length = best.length, straight = math.floor(C.dist(posA, posB)), a = best.a, b = best.b, tries = tries }
		if o.dry then return r end
		if o.maxCost and best.cost > o.maxCost then error(string.format("road costs %.0f, over maxCost %.0f", best.cost, o.maxCost), 0) end
		r.paid = N.commit({ finish = function() return best.raw end }).paid
		return r
	end
	function R.where(id)
		if not id or id < 0 then return nil end
		local c = C.comp(id, "CONSTRUCTION")
		if c then local m = c.transf:cols(3) return { m.x, m.y } end
		local e = N.edge(id)
		if e then return (N.at(e, 0.5)) end
		return nil
	end

	local AS = { async = true }
	B.reg("road.distance", "两地之间现有公路的行车距离。a/b = 实体id 或 [x,y]。返回 road（nil=不通）和 straight", function(q)
		C.need()
		local pa = type(q.a) == "table" and q.a or B.D.target({ near = q.a })
		local pb = type(q.b) == "table" and q.b or B.D.target({ near = q.b })
		local a, b = R.nearest(pa), R.nearest(pb)
		if not a or not b then return { straight = math.floor(C.dist(pa, pb)), reachable = false } end
		local d = R.distance(a, b)
		return { road = d and math.floor(d), straight = math.floor(C.dist(pa, pb)), reachable = d ~= nil }
	end, { async = true, read = true })
	B.reg("build.road", "修一条连接路。a/b = 实体id 或 [x,y]，自动选线避开建筑、水面和陡坡；dry=true 只报价；maxCost 超过就不建", function(q)
		C.free()
		local pa = type(q.a) == "table" and q.a or B.D.target({ near = q.a })
		local pb = type(q.b) == "table" and q.b or B.D.target({ near = q.b })
		return R.build(pa, pb, q)
	end, AS)
end
