-- 引导脚本：由游戏自带的 `--script <文件>` 入口加载，两代共用。
-- 只做三件事：收发信箱、按帧推进命令协程、装载客户端推送的模块（bridge/*.lua）。
-- 玩法命令都在模块里，改模块不用重启游戏。
-- 运行在 Console State：主菜单和对局中都存活，权限和 GUI 状态相同。
function data()

local B = { bootVersion = 1, cmds = {}, mods = {}, tick = 0, trace = {}, traceSeq = 0, hooks = {} }
local isTF2 = type(io) == "table"
B.game = isTF2 and "tf2" or "tf3"

local function clock()
	local ok, t = pcall(function() return os.clock() end)
	if ok and t then return t end
	return api.util.getApplicationTime()
end
B.clock = clock

function B.log(s)
	pcall(print, "[tfctl] " .. tostring(s))
end

-- ---------------------------------------------------------------- JSON
local ARR = {}
B.ARR = ARR
function B.arr(t) return setmetatable(t or {}, ARR) end
B.null = setmetatable({}, { __tostring = function() return "null" end })

local esc = { ['"'] = '\\"', ['\\'] = '\\\\', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t', ['\b'] = '\\b', ['\f'] = '\\f' }
local function encStr(s)
	return '"' .. s:gsub('[%c"\\]', function(c) return esc[c] or string.format("\\u%04x", c:byte()) end) .. '"'
end
local function encNum(n)
	if n ~= n or n == math.huge or n == -math.huge then return "null" end
	if n == math.floor(n) and math.abs(n) < 1e15 then return string.format("%.0f", n) end
	return string.format("%.10g", n)
end
local function enc(v, out, depth)
	local t = type(v)
	if v == nil or v == B.null then out[#out + 1] = "null"
	elseif t == "boolean" then out[#out + 1] = tostring(v)
	elseif t == "number" then out[#out + 1] = encNum(v)
	elseif t == "string" then out[#out + 1] = encStr(v)
	elseif t == "table" then
		if depth > 40 then out[#out + 1] = '"<deep>"' return end
		if getmetatable(v) == ARR or v[1] ~= nil then
			out[#out + 1] = "["
			for i = 1, #v do
				if i > 1 then out[#out + 1] = "," end
				enc(v[i], out, depth + 1)
			end
			out[#out + 1] = "]"
		else
			out[#out + 1] = "{"
			local keys = {}
			for k in pairs(v) do keys[#keys + 1] = k end
			table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)
			for i, k in ipairs(keys) do
				if i > 1 then out[#out + 1] = "," end
				out[#out + 1] = encStr(tostring(k))
				out[#out + 1] = ":"
				enc(v[k], out, depth + 1)
			end
			out[#out + 1] = "}"
		end
	else
		out[#out + 1] = encStr("<" .. tostring(v) .. ">")
	end
end
function B.encode(v)
	local out = {}
	enc(v, out, 0)
	return table.concat(out)
end

local unesc = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t", ['"'] = '"', ["\\"] = "\\", ["/"] = "/" }
local function utf8c(c)
	if c < 0x80 then return string.char(c) end
	if c < 0x800 then return string.char(0xC0 + math.floor(c / 0x40), 0x80 + c % 0x40) end
	if c < 0x10000 then return string.char(0xE0 + math.floor(c / 0x1000), 0x80 + math.floor(c / 0x40) % 0x40, 0x80 + c % 0x40) end
	return string.char(0xF0 + math.floor(c / 0x40000), 0x80 + math.floor(c / 0x1000) % 0x40, 0x80 + math.floor(c / 0x40) % 0x40, 0x80 + c % 0x40)
end
function B.decode(s)
	local i = 1
	local val
	local function ws() i = s:find("%S", i) or #s + 1 end
	local function str()
		local out, j = {}, i + 1
		while true do
			local k = s:find('["\\]', j)
			if not k then error("json: unterminated string") end
			out[#out + 1] = s:sub(j, k - 1)
			if s:sub(k, k) == '"' then i = k + 1 return table.concat(out) end
			local e = s:sub(k + 1, k + 1)
			if e == "u" then
				local c = tonumber(s:sub(k + 2, k + 5), 16)
				j = k + 6
				if c >= 0xD800 and c < 0xDC00 and s:sub(j, j + 1) == "\\u" then
					local d = tonumber(s:sub(j + 2, j + 5), 16)
					c = 0x10000 + (c - 0xD800) * 0x400 + (d - 0xDC00)
					j = j + 6
				end
				out[#out + 1] = utf8c(c)
			else
				out[#out + 1] = unesc[e] or e
				j = k + 2
			end
		end
	end
	val = function()
		ws()
		local c = s:sub(i, i)
		if c == "{" then
			local t = {}
			i = i + 1 ws()
			if s:sub(i, i) == "}" then i = i + 1 return t end
			while true do
				ws()
				local k = str()
				ws() i = i + 1
				local v = val()
				if v ~= nil then t[k] = v end
				ws()
				c = s:sub(i, i) i = i + 1
				if c == "}" then return t end
				if c ~= "," then error("json: expected , at " .. i) end
			end
		elseif c == "[" then
			local t = B.arr()
			i = i + 1 ws()
			if s:sub(i, i) == "]" then i = i + 1 return t end
			local n = 0
			while true do
				n = n + 1
				t[n] = val()
				ws()
				c = s:sub(i, i) i = i + 1
				if c == "]" then return t end
				if c ~= "," then error("json: expected , at " .. i) end
			end
		elseif c == '"' then return str()
		elseif s:sub(i, i + 3) == "true" then i = i + 4 return true
		elseif s:sub(i, i + 4) == "false" then i = i + 5 return false
		elseif s:sub(i, i + 3) == "null" then i = i + 4 return nil
		end
		local a, b = s:find("^-?[%d%.eE+-]+", i)
		if not a then error("json: unexpected " .. c .. " at " .. i) end
		i = b + 1
		return tonumber(s:sub(a, b))
	end
	return val()
end

-- ---------------------------------------------------------------- 信箱
local recv, send
if isTF2 then
	-- 脚本路径就是仓库里的 bridge/boot.lua，由它推出信箱目录
	local src = debug.getinfo(1, "S").source
	local dir = (src:match('^%[string "(.*)"%]$') or src:gsub("^@", "")):gsub("\\", "/"):match("^(.*)/bridge/[^/]*$")
	dir = (dir or ".") .. "/ipc/tf2/"
	B.ipc = dir
	-- 这里的 os 没有 remove/rename：请求文件首行是编号，读过的编号写进 ack.txt，客户端据此覆盖下一条
	local lastId
	recv = function()
		local f = io.open(dir .. "req.json", "rb")
		if not f then return nil end
		local id = f:read("*l")
		if not id or id == lastId then f:close() return nil end
		local s = f:read("*a")
		f:close()
		if s:sub(-1) ~= "\n" then return nil end
		lastId = id
		local g = io.open(dir .. "ack.txt", "wb")
		if g then g:write(id) g:close() end
		return s
	end
	send = function(id, s)
		local f, e = io.open(dir .. "res-" .. id .. ".json", "wb")
		if not f then B.log("cannot write " .. tostring(e)) return end
		f:write(s)
		f:close()
	end
else
	-- TF3 的脚本没有 io。saveUserdata 只接受几个固定目录，借用只有地图编辑器会读的 towns_industries。
	-- 内容是 JSON，引号和反斜杠先换成 ~q ~b，避免依赖游戏的字符串转义。
	local dir = "towns_industries"
	B.ipc = dir
	local un = { q = '"', b = "\\", t = "~", n = "\n" }
	recv = function()
		for _, name in ipairs(app.getAllUserdata(dir)) do
			name = tostring(name):gsub("%.lua$", "")
			if name:sub(1, 10) == "tfctl_req_" then
				local t = app.loadUserdata(dir, name)
				app.removeUserdata(dir, name)
				if t and t.json then return (t.json:gsub("~(.)", un)) end
			end
		end
	end
	local e2 = { ["~"] = "~t", ['"'] = "~q", ["\\"] = "~b", ["\n"] = "~n" }
	send = function(id, s)
		app.saveUserdata(dir, "tfctl_res_" .. id, { json = s:gsub('[~"\\\n]', e2), done = true })
	end
end

-- ---------------------------------------------------------------- trace（由客户端取走并落盘）
function B.ev(kind, t)
	t = t or {}
	B.traceSeq = B.traceSeq + 1
	t.seq = B.traceSeq
	t.kind = kind
	t.t = math.floor(clock() * 100) / 100
	if B.gameTime then local ok, g = pcall(B.gameTime) if ok and g then t.game = g end end
	local tr = B.trace
	tr[#tr + 1] = t
	if #tr > 4000 then for _ = 1, 1000 do table.remove(tr, 1) end end
	return t
end

-- ---------------------------------------------------------------- 命令
-- 默认同步：命令函数直接在主 Lua 线程里跑完就应答。
-- 要等游戏执行的命令注册时带 async=true，跑在协程里：B.sleep(n) 等 n 帧，B.await(fn) 等 fn(resolve) 回调。
-- TF2 的旧接口 game.interface.* 直接读主线程的栈，协程里必须经 B.onMain(fn) 调用；api.* 没有这个限制。
local running = {}
local MAIN = {}
function B.sleep(n) for _ = 1, n or 1 do coroutine.yield() end end
function B.waitFor(pred, seconds, what)
	local t0 = clock()
	while true do
		local v = pred()
		if v then return v end
		if clock() - t0 > (seconds or 10) then error((what or "condition") .. " timed out after " .. (seconds or 10) .. " s", 0) end
		coroutine.yield()
	end
end
function B.await(start, seconds, what)
	local box
	start(function(a, b, c) box = { a, b, c } end)
	B.waitFor(function() return box end, seconds or 30, what or "callback")
	return box[1], box[2], box[3]
end
-- 在主线程执行 fn 并返回它的第一个返回值
function B.onMain(fn)
	local co, isMain = coroutine.running()
	if not co or isMain then return fn() end
	local box = { fn = fn }
	coroutine.yield(MAIN, box)
	if not box.ok then error(box.res, 0) end
	return box.res
end

function B.reg(name, help, fn, opt)
	opt = opt or {}
	B.cmds[name] = { help = help, fn = fn, admin = opt.admin, read = opt.read, async = opt.async, args = opt.args }
end

local function respond(id, ok, res, err)
	local s
	local good, e = pcall(function() s = B.encode({ id = id, ok = ok, result = res, error = err, tick = B.tick }) end)
	if not good then s = B.encode({ id = id, ok = false, error = "encode failed: " .. tostring(e) }) end
	send(id, s)
end

local function finish(r, ok, res)
	local err = not ok and tostring(res) or nil
	if err and r.read then B.ev("read_error", { cmd = r.name, args = r.args, error = err }) end
	if ok and res == nil then res = true end
	if not r.read then B.ev("cmd", { cmd = r.name, args = r.name == "module.load" and { name = r.args.name, hash = r.args.hash } or r.args, ok = ok, error = err, dt = math.floor((clock() - r.t0) * 1000) }) end
	respond(r.id, ok, ok and res or nil, err)
end

local function start(req)
	local id, name, args = req.id, req.cmd, req.args or {}
	-- 客户端已经放弃等待的请求不再执行：否则加载结束后会突然补跑一条旧命令
	if req.expires and os and os.time and os.time() > req.expires then return end
	local c = B.cmds[name]
	if not c then return respond(id, false, nil, "unknown command: " .. tostring(name) .. " (see help)") end
	if c.admin and not req.admin then return respond(id, false, nil, name .. " needs admin; run `python -m tfctl.cli admin on`") end
	local r = { id = id, name = name, args = args, read = c.read, t0 = clock() }
	if c.async then
		r.co = coroutine.create(c.fn)
		running[#running + 1] = r
	else
		local ok, res = pcall(c.fn, args)
		-- TF2 的 C++ 查询偶尔报 not enough memory，回收一次再查就好；只对只读命令重试
		if not ok and c.read and tostring(res):find("not enough memory", 1, true) then
			pcall(collectgarbage, "collect")
			ok, res = pcall(c.fn, args)
		end
		finish(r, ok, res)
	end
end

local function pump()
	local i = 1
	while i <= #running do
		local r = running[i]
		local ok, a, b = coroutine.resume(r.co, r.args)
		while ok and a == MAIN do
			b.ok, b.res = pcall(b.fn)
			ok, a, b = coroutine.resume(r.co)
		end
		if not ok or coroutine.status(r.co) == "dead" then
			table.remove(running, i)
			finish(r, ok, a)
		else
			i = i + 1
		end
	end
end

B.reg("ping", "桥是否在线", function() return { game = B.game, boot = B.bootVersion, tick = B.tick, clock = clock(), locale = _locale or nil, modules = B.mods } end, { read = true })
B.reg("module.load", "装载一个桥模块（客户端内部使用）", function(a)
	local f, e = load(a.source, "=" .. a.name)
	if not f then error("load " .. a.name .. ": " .. tostring(e), 0) end
	f()(B)
	B.mods[a.name] = a.hash
	return { loaded = a.name, hash = a.hash }
end)
B.reg("trace.take", "取走序号大于 since 的 trace", function(a)
	local out = B.arr()
	for _, t in ipairs(B.trace) do if t.seq > (a.since or 0) then out[#out + 1] = t end end
	return out
end, { read = true })
B.reg("help", "列出全部命令", function()
	local out = B.arr()
	for k, c in pairs(B.cmds) do out[#out + 1] = { cmd = k, help = c.help, admin = c.admin or nil, read = c.read or nil } end
	table.sort(out, function(a, b) return a.cmd < b.cmd end)
	return out
end, { read = true })
B.reg("lua", "执行一段 Lua（仅调试）", function(a)
	local f, e = load("local B = ... " .. a.code, "=lua")
	if not f then error(tostring(e), 0) end
	return f(B)
end, { admin = true })

local lastErr
local function step()
	B.tick = B.tick + 1
	-- TF3 要列目录，隔帧查一次
	if isTF2 or B.tick % 2 == 0 then
		local s = recv()
		if s then
			local ok, req = pcall(B.decode, s)
			if ok and type(req) == "table" and req.id then start(req) else B.log("bad request: " .. tostring(req)) end
		end
	end
	pump()
	for _, h in pairs(B.hooks) do h() end
end

-- app.startGame / loadGame / stopGame / quit 用 C++ 异常跳出界面循环，被 pcall 或协程截住会让游戏崩溃。
-- 命令里用 B.outside(fn) 排队，等应答写出后在 update 最外层执行。
local outside = {}
function B.outside(fn) outside[#outside + 1] = { fn = fn, at = B.tick + 2 } end

B.log("boot " .. B.game .. " ipc=" .. tostring(B.ipc))
return {
	update = function()
		local ok, e = pcall(step)
		if not ok and tostring(e) ~= lastErr then lastErr = tostring(e) B.log("ERROR " .. lastErr) end
		if outside[1] and B.tick >= outside[1].at then table.remove(outside, 1).fn() end
	end,
	handleEvent = function(id, name, param)
		if B.onEvent then
			local ok, e = pcall(B.onEvent, id, name, param)
			if not ok and tostring(e) ~= lastErr then lastErr = tostring(e) B.log("ERROR event " .. lastErr) end
		end
	end,
}
end
