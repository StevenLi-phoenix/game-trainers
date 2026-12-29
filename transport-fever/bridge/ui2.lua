-- TF2 的界面访问：遍历组件树、读文字、点按钮、选下拉框。走控件自己的 click/select，和鼠标点一样触发回调。
return function(B)
	if B.game ~= "tf2" then return end
	local U = {}
	B.ui = U

	local function try(f, ...) local ok, r = pcall(f, ...) if ok then return r end end
	U.try = try
	-- 先看方法在不在再调用：这个引擎抛一次 Lua 错误要毫秒级，靠 pcall 试错会很慢
	local function has(c, m) local f = c[m] return f ~= nil end
	local function call(c, m, ...) if has(c, m) then return try(c[m], c, ...) end end
	U.callm = call
	function U.cast(c) return try(api.gui.util.downcast, c) or c end
	function U.kind(c)
		return try(function() return (getmetatable(c).__type.name:gsub("^UI::", ""):gsub("^C(%u)", "%1")) end) or "?"
	end
	-- 组件的子项：普通组件看布局，布局按 getItem 枚举，滚动区/标签页有自己的内容
	function U.children(c)
		local out = {}
		local seen = {}
		local function add(x) if x and not seen[tostring(x)] then seen[tostring(x)] = true out[#out + 1] = U.cast(x) end end
		local n = has(c, "getItem") and call(c, "getNumItems")
		if n then for i = 0, n - 1 do add(call(c, "getItem", i)) end end
		add(call(c, "getLayout"))
		-- 滚动区的内容两条路都能到，只在布局为空时再走 getContent
		if #out == 0 then add(call(c, "getContent")) end
		return out
	end
	function U.text(c)
		return call(c, "getText")
	end
	function U.id(c)
		local s = call(c, "getId")
		if s and s ~= "" then return s end
	end
	function U.visible(c)
		local v = call(c, "isVisible")
		return v ~= false
	end
	function U.walk(root, fn, depth, hidden)
		local visits = 0
		local function go(c, d, path)
			visits = visits + 1
			if visits > 6000 then return "stop" end
			if not hidden and not U.visible(c) then return end
			local r = fn(c, d, path)
			if r == "stop" then return "stop" end
			if r == "skip" then return end
			if d < (depth or 40) then
				for i, k in ipairs(U.children(c)) do if go(k, d + 1, path .. "." .. i) == "stop" then return "stop" end end
			end
		end
		return go(U.cast(root), 0, "0")
	end
	function U.root()
		return api.gui.util.getById("menuUI") or api.gui.util.getById("ingameMenu")
	end
	-- 按钮上的文字（取子孙里的第一段文本）
	function U.label(c)
		local t
		U.walk(c, function(x) local s = U.text(x) if s and s ~= "" then t = s return "stop" end end, 8)
		return t
	end

	-- 列出可操作的控件。编号在下一次 ui.list 前有效；ui.click 会核对文字，避免点到已经换掉的按钮
	local last = {}
	local ACT = { Button = true, ToggleButton = true, CheckBox = true, ComboBox = true, List = true, TabWidget = true, Slider = true, Slider2 = true, TextInputField = true, SpinBox = true, DoubleSpinBox = true }
	function U.list(root)
		local out, seen = {}, {}
		last = {}
		U.walk(root or U.root(), function(c)
			local k = U.kind(c)
			if ACT[k] then
				local label, rect = U.label(c), U.rect(c)
				local key = k .. tostring(rect) .. (label or "")
				if not seen[key] then
					seen[key] = true
					last[#last + 1] = c
					local e = { i = #last, kind = k, label = label, enabled = call(c, "isEnabled"), rect = rect }
					if k == "ComboBox" then e.index, e.count = c:getCurrentIndex(), c:getNumItems() end
					if k == "ToggleButton" or k == "CheckBox" then e.on = call(c, "isSelected") end
					out[#out + 1] = e
				end
				if k ~= "TabWidget" and k ~= "List" then return "skip" end
			end
		end)
		return out
	end
	function U.rect(c)
		local r = call(c, "getContentRect")
		if r then return string.format("%d,%d,%d,%d", r.x, r.y, r.w, r.h) end
	end
	function U.get(i, label)
		local c = last[i]
		if not c then error("no such control: " .. tostring(i) .. " (run ui.list again)", 0) end
		if label and U.label(c) ~= label then error("control " .. i .. " is now '" .. tostring(U.label(c)) .. "'", 0) end
		return c
	end
	-- 列表里给出的可能是下拉框里的按钮，往上找到 ComboBox 本体
	function U.castCombo(c)
		for _ = 1, 5 do if U.kind(c) == "ComboBox" then return c end c = U.cast(c:getParent()) end
		error("not a combo box", 0)
	end
	function U.find(label, kind)
		for _, e in ipairs(U.list()) do if e.label == label and (not kind or e.kind == kind) then return last[e.i] end end
	end
	-- 点击可能触发换页或开局，要放到 update 最外层执行；那里出错会直接崩游戏，所以排队前先确认控件支持这个操作
	function U.press(c)
		if has(c, "click") then
			B.outside(function() c:click() end)
		elseif has(c, "setSelected") and has(c, "isSelected") then
			local v = not c:isSelected()
			B.outside(function() c:setSelected(v, true) end)
		else
			error("control " .. U.kind(c) .. " cannot be pressed", 0)
		end
	end
	function U.byId(id)
		local c = api.gui.util.getById(id)
		return c and U.cast(c)
	end
	B.reg("ui.list", "列出可操作的控件。默认当前菜单；root=组件id 看某个窗口，如 menu.finances、menu.construction", function(a)
		local r = a.root and (U.byId(a.root) or error("no component with id " .. a.root, 0))
		return U.list(r)
	end, { read = true })
	B.reg("ui.open", "按组件 id 点按钮，如 menu.financesButton", function(a)
		local c = U.byId(a.id or "") or error("no component with id " .. tostring(a.id), 0)
		U.press(c)
		B.sleep(6)
		return { pressed = a.id }
	end, { async = true })
	B.reg("ui.text", "读一个窗口里的全部文字（任务窗、财务窗等）", function(a)
		local r = a.root and (U.byId(a.root) or error("no component with id " .. a.root, 0)) or U.root()
		local o, seen = B.arr(), {}
		U.walk(r, function(c) local t = U.text(c) if t and t ~= "" and not seen[t] then seen[t] = true o[#o + 1] = t end end)
		return o
	end, { read = true })
	B.reg("ui.click", "点第 i 个控件；带 label 时先核对文字", function(a)
		local c = a.i and U.get(a.i, a.label) or U.find(a.label, "Button")
		if not c then error("no button labelled " .. tostring(a.label), 0) end
		if tostring(U.label(c)):lower():find("debug") then error("debug buttons are off limits (docs/integrity.md)", 0) end
		U.press(c)
		B.sleep(6)
		return { clicked = a.label or U.label(c) }
	end, { async = true })
	B.reg("ui.select", "下拉框/列表选第 index 项（从 0 开始）", function(a)
		local c = U.get(a.i, a.label)
		local p = c
		for _ = 1, 4 do if U.kind(p) == "ComboBox" or U.kind(p) == "List" then break end p = U.cast(p:getParent()) end
		if U.kind(p) == "ComboBox" then p:setSelected(a.index, true) else p:select(a.index, true) end
		B.sleep(3)
		return true
	end, { async = true })
end
