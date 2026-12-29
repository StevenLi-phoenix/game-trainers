-- 会话：主菜单、开局、读档、存档、变速、推进时间、退出。
return function(B)
	local C = B.C
	local tf2 = B.game == "tf2"
	local S = {}
	B.S = S

	B.reg("app.quit", "退出游戏程序（不存盘）", function()
		B.outside(function() app.quit(true) end)
		return { quitting = true }
	end)

	function S.where()
		if C.inGame() then return "game" end
		if tf2 then
			local m = api.gui.util.getById("menuUI")
			if not m or not m:isVisible() then return "loading" end
			-- 开屏动画期间菜单对象已经在了，但点它会崩
			local splash, nav = false, false
			B.ui.walk(m, function(c)
				local n = B.ui.callm(c, "getName") or ""
				if n:find("^SplashScreen") then splash = true return "stop" end
				if n == "MainMenu" or n == "NavList::Content" then nav = true return "stop" end
			end, 12)
			return nav and not splash and "menu" or "loading"
		end
		return S.whereTF3 and S.whereTF3() or "menu"
	end

	B.reg("session.where", "现在在哪：menu 主菜单 / loading 加载中 / game 对局中", function() return { where = S.where(), game = B.game } end, { read = true })

	if tf2 then
		local U = B.ui
		-- 菜单里每个下拉框左边的文字，用来按名字找控件
		local function combos()
			local out = {}
			for _, e in ipairs(U.list()) do if e.kind == "ComboBox" then out[#out + 1] = e end end
			return out
		end
		local function click(label, seconds)
			local c = B.waitFor(function() return U.find(label, "Button") end, seconds or 20, "button " .. label)
			B.waitFor(function() return c:isEnabled() end, seconds or 20, "button " .. label .. " enabled")
			U.press(c)
			B.sleep(8)
		end
		-- 菜单文字按当前语言匹配；译文由客户端从游戏的 base.mo 查好带过来（控制台环境里的 _() 不翻译）
		local labels = {}
		local L = function(s) return labels[s] or s end
		B.reg("session.new", "从主菜单开新局（走菜单界面）。size 0-6，ratio 0-4，towns/industries 0-3，climate 温带0/干旱1/热带2，year 1850-2000 每 10 年一档，difficulty 0-3，vehicles 欧0/美1/亚2，seed；mods=true 才保留已勾选的 mod", function(a)
			if S.where() ~= "menu" then error("not in the main menu", 0) end
			labels = a.labels or {}
			a.labels = nil
			click(L("Free Game"))
			-- 先把地图改小：进页面就会按上次的尺寸生成预览，大图要堵十几秒
			local cb = B.waitFor(function() local c = combos() return #c >= 4 and c end, 60, "new game page")
			local function sel(e, idx, what)
				if idx == nil or e.index == idx then return end
				if idx < 0 or idx >= e.count then error(what .. " must be 0.." .. (e.count - 1), 0) end
				U.castCombo(U.get(e.i)):setSelected(idx, true)
				B.sleep(2)
			end
			sel(cb[1], a.size or 1, "size") sel(cb[2], a.ratio or 0, "ratio") sel(cb[3], a.towns or 1, "towns") sel(cb[4], a.industries or 1, "industries")
			local tg = {}
			for _, e in ipairs(U.list()) do
				if e.kind == "ToggleButton" then tg[#tg + 1] = U.get(e.i) end
				if e.kind == "TextInputField" and a.seed then U.get(e.i):setText(tostring(a.seed), true) end
			end
			if a.climate and tg[a.climate + 1] then tg[a.climate + 1]:setSelected(true, true) end
			B.sleep(4)
			click(L("Next"), 60)
			if not a.mods then
				click(L("Settings..."), 30)
				click(L("Disable all"), 30)
				click(L("Apply"), 30)
			end
			cb = B.waitFor(function() local c = combos() return #c >= 5 and c end, 30, "game options page")
			local year = a.year or 1900
			sel(cb[1], math.floor((year - 1850) / 10 + 0.5), "year")
			sel(cb[2], a.difficulty or 1, "difficulty")
			sel(cb[3], a.townCargo, "townCargo") sel(cb[4], a.closure, "closure") sel(cb[5], a.density, "density")
			if a.vehicles then
				tg = {}
				for _, e in ipairs(U.list()) do if e.kind == "ToggleButton" then tg[#tg + 1] = U.get(e.i) end end
				tg[a.vehicles + 1]:setSelected(true, true)
			end
			B.sleep(4)
			click(L("Start"), 120)
			B.ev("session", { what = "new", args = a })
			return { starting = true }
		end, { async = true })
	end

	if tf2 then
		local U = B.ui
		-- TF2 没有存盘接口，走游戏内菜单。存档名强制带 tfctl_ 前缀，并在点保存前读回核对：
		-- 输入框默认填着玩家自己存档的名字，直接点会覆盖它
		B.reg("session.save", "存档（名字自动加 tfctl_ 前缀，不会盖掉玩家自己的存档）", function(a)
			C.need()
			local L = function(k) return (a.labels or {})[k] or k end
			local name = tostring(a.name or "main"):gsub("[^%w_%-]", "_")
			if name:sub(1, 6) ~= "tfctl_" then name = "tfctl_" .. name end
			local menu = U.byId("ingameMenu")
			if not menu:isVisible() then U.press(U.byId("menu.fileMenuButton")) end
			B.waitFor(function() return U.byId("ingameMenu"):isVisible() end, 10, "file menu")
			B.sleep(5)
			local function field() for _, e in ipairs(U.list()) do if e.kind == "TextInputField" then return U.get(e.i) end end end
			if not field() then U.press(U.byId("ingameMenu.saveGameButton")) end
			local f = B.waitFor(field, 10, "save page")
			f:setText(name, true)
			B.sleep(5)
			if U.text(f) ~= name then error("save name field shows '" .. tostring(U.text(f)) .. "', refusing to save", 0) end
			U.press(B.waitFor(function() return U.find(L("Save"), "Button") end, 5, "save button"))
			B.sleep(10)
			-- 同名的 tfctl_ 存档会弹覆盖确认
			local confirmed
			local yes = U.find(L("Yes"), "Button") or U.find(L("OK"), "Button")
			if yes then confirmed = true U.press(yes) B.sleep(10) end
			B.waitFor(function() return not field() end, 60, "save to finish")
			B.sleep(5)
			local back = U.byId("ingameMenu.backButton")
			if U.byId("ingameMenu"):isVisible() and back then U.press(back) end
			B.ev("session", { what = "save", name = name })
			return { saved = name, overwritten = confirmed }
		end, { async = true })
	end

	B.reg("session.load", "读取存档（name 不带扩展名）", function(a)
		if not a.name then error("name required", 0) end
		if S.where() ~= "menu" then error("not in the main menu; session.stop first (unsaved progress is lost)", 0) end
		B.ev("session", { what = "load", name = a.name })
		if tf2 then
			B.outside(function() app.loadGame((a.name:gsub("%.sav$", ""))) end)
		else
			S.loadTF3(a.name)
		end
		return { loading = a.name }
	end)

	if tf2 then
		B.reg("session.stop", "结束对局回主菜单（不存盘，先 session.save）", function()
			C.need()
			B.ev("session", { what = "stop" })
			B.outside(function() app.stopGame() end)
			return { stopping = true }
		end)
	end

	-- ---------------- 对局内
	B.reg("speed", "设置速度：0 暂停，1、2、3 对应界面上的三档", function(a)
		C.need()
		local n = tonumber(a.x) or 0
		local mult = ({ [0] = 0, 1, 2, 4 })[n]
		if not mult then error("x must be 0..3", 0) end
		C.send(C.make.setGameSpeed(mult), 10)
		return C.time()
	end, { async = true })

	-- 推进 days 天后暂停。等的是游戏时间，不是现实时间；中途缺钱（余额跌破 floor）提前停
	B.reg("advance", "跑 days 天（1-90）再暂停；speed=1..3；floor=余额低于它就提前停", function(a)
		C.need()
		local days = tonumber(a.days) or 10
		if days <= 0 or days > 90 then error("days must be 1..90; the client splits longer runs", 0) end
		local mult = ({ 1, 2, 4 })[a.speed or 3]
		local t0, b0 = C.time(), C.balance()
		local want = t0.seconds + days * t0.msPerDay / 1000
		local real = B.clock()
		C.send(C.make.setGameSpeed(mult), 10)
		local stopped
		B.waitFor(function()
			local t = C.time()
			if t.seconds >= want then return true end
			if a.floor and C.balance() < a.floor then stopped = "balance below floor" return true end
			-- 存盘、弹窗会让游戏自己暂停：恢复速度继续
			if t.speed == 0 and B.clock() - real > 3 then api.cmd.sendCommand(C.make.setGameSpeed(mult)) end
		end, math.max(60, days * t0.msPerDay / 1000 * 3), "advance")
		C.send(C.make.setGameSpeed(0), 10)
		local t1, b1 = C.time(), C.balance()
		return { from = t0.date, to = t1.date, balance = b1, change = b0 and b1 and b1 - b0, stopped = stopped, realSeconds = C.round(B.clock() - real, 1) }
	end, { async = true })
end
